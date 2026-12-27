"""Unit tests for rocketlib depends.py — the runtime dependency installer.

These exercise the pure, filesystem-level logic (requirement discovery, the
constraints cache key, the combined-requirements file, uv argument building)
without uv, pip, or a network. Every test redirects the "engine executable
directory" into ``tmp_path`` so nothing touches a real engine cache.
"""

import errno
import hashlib
import io
import os
import sys
import threading
from types import SimpleNamespace

import pytest

import depends


@pytest.fixture
def exe_dir(tmp_path, monkeypatch):
    """Point depends at a throwaway engine directory and return it.

    Laid out as a deployed server: no `ai` is found by import, so ai's files are
    the ones under the engine's own ai/ folder, and rocketlib sits under lib/.
    Without this the real `ai` and rocketlib on the test's sys.path would be read.
    No node folder is named: a test names its own (``depends.use_node_folders``), and
    the list is the test's own, so no test's folders reach another test.
    """
    monkeypatch.setattr(depends, '_get_executable_dir', lambda: str(tmp_path))
    monkeypatch.setattr(depends, '_imported_ai_root', lambda: None, raising=False)
    monkeypatch.setattr(depends, '_get_lib_dir', lambda: str(tmp_path / 'lib'), raising=False)
    monkeypatch.setattr(depends, '_node_folders', [])
    monkeypatch.setattr(depends, '_env_dir', None)
    return tmp_path


def _write(path, text='x\n'):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')
    return path


class TestFindRequirementFiles:
    def test_matches_root_core_and_ai_globs_only(self, exe_dir):
        """The base set: the engine's root, the shared core under nodes/core, ai's and rocketlib's files."""
        _write(exe_dir / 'requirements.txt')
        _write(exe_dir / 'nodes' / 'core' / 'requirements.txt')
        _write(exe_dir / 'nodes' / 'core' / 'sub' / 'requirements_gpu.txt')
        _write(exe_dir / 'ai' / 'x' / 'y' / 'requirements.txt')
        _write(exe_dir / 'lib' / 'rocketlib' / 'requirements.txt')
        _write(exe_dir / 'other' / 'requirements.txt')  # outside every glob
        _write(exe_dir / 'nodes' / 'core' / 'notes.txt')  # wrong name
        _write(exe_dir / 'nodes' / 'requirements.txt')  # the nodes root: not the shared core
        _write(exe_dir / 'nodes' / 'a' / 'requirements.txt')  # a node folder: no base file
        _write(exe_dir / 'nodes' / 'a' / 'requirements_gpu.txt')

        found = {os.path.relpath(f, exe_dir) for f in depends._find_requirement_files()}

        assert found == {
            'requirements.txt',
            os.path.join('nodes', 'core', 'requirements.txt'),
            os.path.join('nodes', 'core', 'sub', 'requirements_gpu.txt'),
            os.path.join('ai', 'x', 'y', 'requirements.txt'),
            os.path.join('lib', 'rocketlib', 'requirements.txt'),
        }

    def test_returns_absolute_paths_without_duplicates(self, exe_dir):
        _write(exe_dir / 'requirements.txt')
        _write(exe_dir / 'nodes' / 'core' / 'requirements.txt')

        found = depends._find_requirement_files()

        assert len(found) == 2
        assert all(os.path.isabs(f) for f in found)
        assert len(found) == len(set(found))

    def test_empty_when_nothing_matches(self, exe_dir):
        assert depends._find_requirement_files() == []
        assert depends._find_node_requirement_files() == []

    def test_a_node_folders_requirement_and_override_files_are_inputs_only_once_the_process_names_it(self, exe_dir):
        """A node a run downloaded (its folder holds the package digest marker) is no input by being under nodes/:
        its files are found once the process names its folder, as node files and never as base files, and those of
        a folder beside it that the process did not name are not found at all.
        """
        named = exe_dir / 'nodes' / 'llm_x'
        _write(named / '.rrnode.sha256', 'abc\n')
        _write(named / 'requirements.txt', 'alpha\n')
        _write(named / 'overrides.txt', 'beta>=2\n')
        _write(named / 'sub' / 'requirements_gpu.txt', 'gamma\n')
        _write(exe_dir / 'nodes' / 'llm_y' / 'requirements.txt', 'delta\n')
        _write(exe_dir / 'nodes' / 'llm_y' / 'overrides.txt', 'epsilon>=2\n')

        # Not named: under nodes/, and an input of nothing
        assert depends._find_requirement_files() == []
        assert depends._find_override_files() == []
        assert depends._find_node_requirement_files() == []
        assert depends._find_node_override_files() == []

        depends.use_node_folders([str(named), str(named), str(exe_dir / 'nodes' / 'not_there')])

        requirements = {os.path.relpath(f, exe_dir) for f in depends._find_node_requirement_files()}
        overrides = {os.path.relpath(f, exe_dir) for f in depends._find_node_override_files()}
        assert requirements == {
            os.path.join('nodes', 'llm_x', 'requirements.txt'),
            os.path.join('nodes', 'llm_x', 'sub', 'requirements_gpu.txt'),
        }
        assert overrides == {os.path.join('nodes', 'llm_x', 'overrides.txt')}
        # Named twice it is one folder, and a folder that is not there is left out
        assert depends._node_folders == [str(named)]
        # A named folder's files are the process's node files: the base set is the same with it
        assert depends._find_requirement_files() == []
        assert depends._find_override_files() == []

    def test_the_hash_changes_for_a_named_node_folder_and_not_for_one_the_process_did_not_name(self, exe_dir):
        """The key covers the base files and the named folders' files; a folder only present under nodes/ is neither."""

        def current():
            return depends._compute_hash(
                depends._find_requirement_files() + depends._find_node_requirement_files(),
                depends._find_override_files() + depends._find_node_override_files(),
            )

        _write(exe_dir / 'ai' / 'requirements.txt', 'pyjwt\n')
        before = current()

        _write(exe_dir / 'nodes' / 'llm_x' / '.rrnode.sha256', 'abc\n')
        _write(exe_dir / 'nodes' / 'llm_x' / 'requirements.txt', 'alpha\n')
        _write(exe_dir / 'nodes' / 'llm_x' / 'overrides.txt', 'beta>=2\n')
        assert current() == before

        depends.use_node_folders([str(exe_dir / 'nodes' / 'llm_x')])
        named = current()
        assert named != before

        # The shared core is part of the base without being named
        _write(exe_dir / 'nodes' / 'core' / 'requirements.txt', 'gamma\n')
        assert current() != named


class TestComputeHash:
    """The constraints cache key: what the files ask for, never where they are or when they were touched."""

    def test_changes_when_a_variable_in_a_line_changes_value(self, tmp_path, monkeypatch):
        """``alpha>=${MIN}`` asks for another version under another value, so the key (and the node-scope shortcut) changes."""
        a = _write(tmp_path / 'a.txt', 'alpha>=${RR_TEST_MIN}\n')
        monkeypatch.delenv('RR_TEST_MIN', raising=False)
        unset = depends._compute_hash([str(a)], [])

        monkeypatch.setenv('RR_TEST_MIN', '1')
        one = depends._compute_hash([str(a)], [])
        monkeypatch.setenv('RR_TEST_MIN', '2')
        two = depends._compute_hash([str(a)], [])

        assert len({unset, one, two}) == 3
        # The expanded line is what is keyed: the same request written out is the same key
        b = _write(tmp_path / 'b.txt', 'alpha>=2\n')
        assert depends._compute_hash([str(b)], []) == two

    def test_stable_for_same_inputs_and_order_independent(self, tmp_path):
        a = _write(tmp_path / 'a.txt', 'one\n')
        b = _write(tmp_path / 'b.txt', 'two\n')

        assert depends._compute_hash([str(a), str(b)], []) == depends._compute_hash([str(b), str(a)], [])

    def test_changes_when_a_file_asks_for_more(self, tmp_path):
        a = _write(tmp_path / 'a.txt', 'one\n')
        before = depends._compute_hash([str(a)], [])

        a.write_text('one\ntwo\n', encoding='utf-8')

        assert depends._compute_hash([str(a)], []) != before

    def test_changes_when_a_file_asking_for_something_new_is_added(self, tmp_path):
        a = _write(tmp_path / 'a.txt', 'one\n')
        b = _write(tmp_path / 'b.txt', 'two\n')

        assert depends._compute_hash([str(a)], []) != depends._compute_hash([str(a), str(b)], [])

    def test_a_copy_elsewhere_a_touch_or_a_comment_only_file_keeps_it(self, tmp_path):
        a = _write(tmp_path / 'one' / 'requirements.txt', 'Requests >= 2.0  # http\n')
        before = depends._compute_hash([str(a)], [])

        copy = _write(tmp_path / 'two' / 'requirements.txt', '# a fresh checkout\nrequests>=2.0\n')
        comments = _write(tmp_path / 'three' / 'requirements.txt', '# nothing to install\n\n')
        os.utime(a, (1, 1))

        assert depends._compute_hash([str(copy)], []) == before
        assert depends._compute_hash([str(a), str(comments)], []) == before

    def test_an_override_line_is_not_a_requirement_line(self, tmp_path):
        a = _write(tmp_path / 'a.txt', 'mcp>=2\n')

        assert depends._compute_hash([str(a)], []) != depends._compute_hash([], [str(a)])

    def test_a_constraint_include_is_not_a_requirement_include(self, tmp_path):
        """``-c pins.txt`` limits versions and installs nothing; ``-r pins.txt`` installs: the keys must differ."""
        _write(tmp_path / 'one' / 'pins.txt', 'demo==1.0\n')
        node = _write(tmp_path / 'one' / 'requirements.txt', 'alpha\n-c pins.txt\n')
        constrained = depends._compute_hash([str(node)], [])

        node.write_text('alpha\n-r pins.txt\n', encoding='utf-8')

        assert depends._compute_hash([str(node)], []) != constrained

        # Still keyed on what is asked, never where: the same files elsewhere keep the key
        _write(tmp_path / 'two' / 'pins.txt', 'demo==1.0\n')
        copy = _write(tmp_path / 'two' / 'requirements.txt', '--constraint=pins.txt\nalpha\n')
        node.write_text('alpha\n-c pins.txt\n', encoding='utf-8')
        assert depends._compute_hash([str(copy)], []) == constrained


class TestCombineRequirements:
    def test_concatenates_in_order_with_source_markers(self, tmp_path):
        a = _write(tmp_path / 'a.txt', 'pkg-a\n')
        b = _write(tmp_path / 'b.txt', 'pkg-b>=1\n')
        out = tmp_path / 'combined.txt'

        depends._combine_requirements([str(a), str(b)], str(out))

        text = out.read_text(encoding='utf-8')
        assert text == f'# Source: {a}\npkg-a\n\n# Source: {b}\npkg-b>=1\n\n'
        assert text.index('pkg-a') < text.index('pkg-b')

    def test_a_relative_include_is_resolved_from_its_own_files_folder(self, tmp_path):
        """packages/ai/tests/requirements.txt names ``-r ../src/ai/requirements.txt``: copied into the cache's
        combined file it must still name that file, not cache/../src/... (the Linux gate's ai:test install failed:
        "failed to read from file .../dist/server/cache/../src/ai/requirements.txt").
        """
        tests = tmp_path / 'packages' / 'ai' / 'tests'
        tests.mkdir(parents=True)
        absolute = os.path.abspath(tmp_path / 'abs' / 'constraints.txt')
        req = _write(
            tests / 'requirements.txt',
            'pytest\n-r ../src/ai/requirements.txt\n  --requirement=../src/web.txt  # web\n'
            f'-c {absolute}\n-r https://example.com/r.txt\n--constraint ../c.txt\n',
        )
        cache = tmp_path / 'dist' / 'cache'
        cache.mkdir(parents=True)
        out = cache / 'combined.txt'

        depends._combine_requirements([str(req)], str(out))

        lines = out.read_text(encoding='utf-8').splitlines()

        def posix(path):
            return os.path.abspath(path).replace('\\', '/')

        assert lines[1] == 'pytest'
        assert lines[2] == f'-r {posix(tmp_path / "packages" / "ai" / "src" / "ai" / "requirements.txt")}'
        assert lines[3] == f'  --requirement={posix(tmp_path / "packages" / "ai" / "src" / "web.txt")}  # web'
        # An absolute path and a URL are left as written
        assert lines[4] == f'-c {absolute}'
        assert lines[5] == '-r https://example.com/r.txt'
        assert lines[6] == f'--constraint {posix(tmp_path / "packages" / "ai" / "c.txt")}'

    def test_a_rewritten_include_has_no_backslash_for_uv_to_read_as_an_escape(self):
        """On Windows the absolute include was C:\\...\\requirements.txt, which uv read with its
        backslashes taken as escapes (C:work...requirements.txt): every rewritten include is written with forward
        slashes, which Windows takes as the same file.
        """
        line = depends._absolute_include('-r ../src/ai/requirements.txt', r'C:\work\x\packages\ai\tests')
        assert '\\' not in line and line.startswith('-r ') and line.endswith('/src/ai/requirements.txt')
        # The pair: a line that is no include is never touched, backslashes and all
        assert depends._absolute_include(r'pkg @ file:///C:\x', r'C:\work') == r'pkg @ file:///C:\x'

    def test_a_quoted_include_is_read_without_its_quotes_and_rewritten_in_them(self, tmp_path):
        """The uv resolver takes the quotes off an include's path itself, so ``-r "/shared/pins.txt"`` names /shared/pins.txt.
        The quoted absolute path stays as written, and a quoted relative path is made absolute inside the same
        quotes, a space in it included, rather than becoming <dir>/"pins.txt", which names no file.
        """
        base = str(tmp_path / 'node')
        absolute = os.path.abspath(tmp_path / 'shared' / 'pins.txt')

        def posix(path):
            return os.path.abspath(path).replace('\\', '/')

        assert depends._absolute_include(f'-r "{absolute}"', base) == f'-r "{absolute}"'
        assert depends._absolute_include('-r "pins.txt"', base) == f'-r "{posix(tmp_path / "node" / "pins.txt")}"'
        assert (
            depends._absolute_include("-c 'my pins.txt'  # pins", base)
            == f"-c '{posix(tmp_path / 'node' / 'my pins.txt')}'  # pins"
        )


class TestConstraintsArgs:
    def test_empty_when_constraints_missing_or_empty(self, tmp_path):
        missing = tmp_path / 'constraints.txt'
        assert depends._constraints_args(str(missing), str(tmp_path)) == []

        missing.write_text('', encoding='utf-8')
        assert depends._constraints_args(str(missing), str(tmp_path)) == []

    def test_relative_c_argument_when_constraints_present(self, tmp_path):
        constraints = _write(tmp_path / 'cache' / 'constraints.txt', 'pyjwt==2.13.0\n')

        assert depends._constraints_args(str(constraints), str(tmp_path)) == [
            '-c',
            os.path.join('cache', 'constraints.txt'),
        ]


class TestEngineFolderWithSpace:
    """uv splits the values of its file-list options on whitespace: each is passed relative to uv's cwd."""

    #: The uv options whose value uv splits on whitespace (a list of files)
    LIST_OPTIONS = ('-c', '--constraints', '--override', '--excludes')

    @pytest.fixture
    def spaced_exe_dir(self, tmp_path, monkeypatch):
        """An engine folder whose path holds a space, laid out as the ``exe_dir`` fixture lays out its own."""
        root = tmp_path / 'engine folder'
        (root / 'cache').mkdir(parents=True)
        monkeypatch.setattr(depends, '_get_executable_dir', lambda: str(root))
        monkeypatch.setattr(depends, '_imported_ai_root', lambda: None, raising=False)
        monkeypatch.setattr(depends, '_get_lib_dir', lambda: str(root / 'lib'), raising=False)
        monkeypatch.setattr(depends, '_node_folders', [])
        monkeypatch.setattr(depends, '_env_dir', None)
        monkeypatch.setattr(depends, '_uv_available', lambda: True)
        monkeypatch.setattr(depends, '_uv_abs_path', lambda: 'uv')
        monkeypatch.setattr(depends, 'updateProgress', lambda message: None)
        return root

    @staticmethod
    def _recording_run(calls):
        """A stand-in for ``subprocess.run`` that records each command line and its cwd, and succeeds."""

        def run(args, **kwargs):
            calls.append((list(args), kwargs.get('cwd')))
            return SimpleNamespace(returncode=0, stderr='', stdout='')

        return run

    def _assert_list_options_relative(self, args, cwd, root):
        """Every file-list option value holds no whitespace and names, from cwd, a file in the engine folder."""
        assert cwd == str(root)
        named = [args[i + 1] for i, a in enumerate(args) if a in self.LIST_OPTIONS]
        assert named, f'no file-list option in {args}'
        for value in named:
            assert not any(c.isspace() for c in value), f'{value!r} would be split by uv'
            assert os.path.isfile(os.path.join(cwd, value)), f'{value!r} names no file from {cwd}'

    def test_a_compile_under_the_base_constraints_names_them_relative(self, spaced_exe_dir, monkeypatch):
        """A node compile under the base constraints names them to uv relative to its cwd, with no space to split on."""
        # uv is not run: each command line and its cwd are recorded
        calls = []
        monkeypatch.setattr(depends.subprocess, 'run', self._recording_run(calls))

        # The compile's inputs in the spaced engine cache, the base constraints where the engine looks for them,
        # so the compile is the one that passes --constraints
        base = _write(spaced_exe_dir / 'cache' / 'base-constraints.txt', 'pyjwt==2.13.0\n')
        overrides = _write(spaced_exe_dir / 'cache' / 'overrides-combined.txt', 'pyjwt==2.13.0\n')
        combined = _write(spaced_exe_dir / 'cache' / 'combined.txt', 'pyjwt\n')
        assert depends._base_constraints_path() == str(base)

        depends._compile_constraints(
            str(spaced_exe_dir / 'cache' / 'constraints.txt'), str(combined), str(overrides), str(base)
        )

        ((args, cwd),) = calls
        assert '--constraints' in args
        self._assert_list_options_relative(args, cwd, spaced_exe_dir)

    @pytest.mark.parametrize(
        ('offline', 'returncodes'),
        [(False, [0]), (False, [1]), (True, [1, 0]), (True, [1, 1])],
        ids=['resolved', 'failed', 'resolved-with-the-network', 'failed-with-the-network'],
    )
    def test_a_compile_that_leaves_packages_out_names_them_in_a_file_beside_its_output_while_uv_runs(
        self, spaced_exe_dir, monkeypatch, offline, returncodes
    ):
        """The names go to uv in a file beside the constraints it writes, relative to its cwd with no space to
        split on, to its second try with the network too; the file is gone once the compile returns,
        resolved or not.
        """
        seen = []
        codes = iter(returncodes)

        def run(args, **kwargs):
            value = args[args.index('--excludes') + 1]
            with open(os.path.join(kwargs.get('cwd'), value), encoding='utf-8') as f:
                seen.append((value, f.read()))
            return SimpleNamespace(returncode=next(codes), stderr='No solution found', stdout='')

        monkeypatch.setattr(depends.subprocess, 'run', run)
        if offline:
            monkeypatch.setenv('UV_OFFLINE', '1')
        else:
            monkeypatch.delenv('UV_OFFLINE', raising=False)
        monkeypatch.setattr(depends, 'error', lambda message: None)
        cache = spaced_exe_dir / 'run' / 'cache'
        overrides = _write(cache / 'overrides-combined.txt', '')
        combined = _write(cache / 'combined.txt', 'pyjwt\n')

        def compile_():
            depends._compile_constraints(
                str(cache / 'constraints.txt'), str(combined), str(overrides), excludes=['torch', 'torchvision']
            )

        if returncodes[-1]:
            with pytest.raises(RuntimeError, match='Failed to compile constraints'):
                compile_()
        else:
            compile_()

        excludes = (os.path.join('run', 'cache', 'constraints.txt.excludes'), 'torch\ntorchvision\n')
        assert seen == [excludes] * len(returncodes)
        assert not any(c.isspace() for c in excludes[0])
        assert list(cache.glob('*.excludes')) == []

    def test_an_excludes_file_that_cannot_be_removed_leaves_the_compiles_own_failure(self, spaced_exe_dir, monkeypatch):
        """A file another process holds is only left behind: the caller still gets the failed compile."""
        monkeypatch.setattr(
            depends.subprocess,
            'run',
            lambda args, **kwargs: SimpleNamespace(returncode=1, stderr='No solution found', stdout=''),
        )
        monkeypatch.delenv('UV_OFFLINE', raising=False)
        monkeypatch.setattr(depends, 'error', lambda message: None)
        real_remove = os.remove

        def remove(path):
            if str(path).endswith('.excludes'):
                raise PermissionError(errno.EACCES, 'held by another process', path)
            real_remove(path)

        monkeypatch.setattr(depends.os, 'remove', remove)
        cache = spaced_exe_dir / 'run' / 'cache'
        overrides = _write(cache / 'overrides-combined.txt', '')
        combined = _write(cache / 'combined.txt', 'pyjwt\n')

        with pytest.raises(RuntimeError, match='Failed to compile constraints'):
            depends._compile_constraints(
                str(cache / 'constraints.txt'), str(combined), str(overrides), excludes=['torch']
            )

    def test_a_dry_run_names_its_constraints_overrides_and_excludes_relative(self, spaced_exe_dir, monkeypatch):
        """A dry run names its constraints, overrides and excludes to uv relative to its cwd, with no space to split on."""
        calls = []
        monkeypatch.setattr(depends.subprocess, 'run', self._recording_run(calls))
        constraints = _write(spaced_exe_dir / 'cache' / 'constraints.txt', 'pyjwt==2.13.0\n')
        _write(spaced_exe_dir / 'cache' / 'overrides-combined.txt', 'pyjwt==2.13.0\n')
        requirements = _write(spaced_exe_dir / 'nodes' / 'demo' / 'requirements.txt', 'pyjwt\n')

        depends._install_dry_run(str(requirements), str(constraints))

        ((args, cwd),) = calls
        assert {'-c', '--override', '--excludes'} <= set(args)
        self._assert_list_options_relative(args, cwd, spaced_exe_dir)

    def test_a_dry_run_names_a_file_with_no_relative_form_by_its_full_path(self, spaced_exe_dir, monkeypatch):
        """A file on another drive than the engine (relpath raises ValueError) is named whole, and the dry run runs."""
        calls = []
        monkeypatch.setattr(depends.subprocess, 'run', self._recording_run(calls))
        constraints = _write(spaced_exe_dir / 'cache' / 'constraints.txt', 'pyjwt==2.13.0\n')
        overrides = _write(spaced_exe_dir / 'cache' / 'overrides-combined.txt', 'pyjwt==2.13.0\n')
        requirements = _write(spaced_exe_dir / 'nodes' / 'demo' / 'requirements.txt', 'pyjwt\n')

        # Every path is on "another drive": Windows' relpath raises ValueError for two drive letters
        def no_relative_form(path, start=None):
            """Refuse a relative form, as Windows' relpath does for a path on another drive."""
            raise ValueError(f'path is on mount {path!r}, start on mount {start!r}')

        monkeypatch.setattr(depends.os.path, 'relpath', no_relative_form)

        try:
            depends._install_dry_run(str(requirements), str(constraints))
        except ValueError as exc:
            pytest.fail(f'a file with no relative form failed the dry run: {exc}')

        # Each file-list option names its file by the full path it was given
        ((args, _cwd),) = calls
        named = {a: args[i + 1] for i, a in enumerate(args) if a in self.LIST_OPTIONS}
        assert named == {
            '-c': str(constraints),
            '--override': str(overrides),
            '--excludes': str(spaced_exe_dir / 'cache' / 'excludes.txt'),
        }


class TestCacheDirs:
    def test_engine_cache_dir_lives_beside_the_executable(self, exe_dir):
        assert depends.engine_cache_dir() == str(exe_dir / 'cache')
        assert not (exe_dir / 'cache').exists()

        assert depends.engine_cache_dir(create=True) == str(exe_dir / 'cache')
        assert (exe_dir / 'cache').is_dir()

    def test_model_cache_dir_is_nested_under_models(self, exe_dir):
        path = depends.model_cache_dir('whisper')

        assert path == str(exe_dir / 'cache' / 'models' / 'whisper')
        assert os.path.isdir(path)

    def test_model_cache_dir_does_not_create_when_asked_not_to(self, exe_dir):
        path = depends.model_cache_dir('whisper', create=False)

        assert path == str(exe_dir / 'cache' / 'models' / 'whisper')
        assert not os.path.isdir(path)


class TestWriteExcludesFile:
    # ``_write_excludes_file`` assumes the cache directory already exists: in
    # production ``depends()`` takes the install lock (which creates it) first.

    def test_always_excludes_uv(self, exe_dir, monkeypatch):
        depends.engine_cache_dir(create=True)
        monkeypatch.setattr(depends.platform, 'system', lambda: 'Darwin')

        path = depends._write_excludes_file()

        assert path == str(exe_dir / 'cache' / 'excludes.txt')
        assert (exe_dir / 'cache' / 'excludes.txt').read_text(encoding='utf-8').splitlines()[0] == 'uv'

    def test_excludes_plain_onnxruntime_off_darwin(self, exe_dir, monkeypatch):
        depends.engine_cache_dir(create=True)
        monkeypatch.setattr(depends.platform, 'system', lambda: 'Linux')

        depends._write_excludes_file()

        assert 'onnxruntime' in (exe_dir / 'cache' / 'excludes.txt').read_text(encoding='utf-8').splitlines()

    @pytest.mark.parametrize('system', ['Darwin', 'Linux', 'Windows'])
    def test_only_the_contrib_opencv_wheel_can_be_resolved(self, exe_dir, monkeypatch, system):
        """Every opencv wheel but opencv-contrib-python is excluded on every platform, so one wheel owns cv2."""
        depends.engine_cache_dir(create=True)
        monkeypatch.setattr(depends.platform, 'system', lambda: system)

        depends._write_excludes_file()

        excluded = (exe_dir / 'cache' / 'excludes.txt').read_text(encoding='utf-8').splitlines()
        assert {'opencv-python', 'opencv-python-headless', 'opencv-contrib-python-headless'} <= set(excluded)
        assert 'opencv-contrib-python' not in excluded
        assert ('onnxruntime' in excluded) == (system != 'Darwin')


class TestEnsureConstraints:
    @pytest.fixture
    def compile_calls(self, monkeypatch):
        """Replace the uv compile with a recorder that writes a fake constraints file.

        Each call is recorded with which compile it was (``kind``: 'base' when it was given no base constraints
        to keep, 'nodes' when it was compiled under them), the requirements and overrides it read while it ran,
        and the base constraints it was given. The base resolves to pyjwt, the nodes to alpha.
        """
        calls = []

        def fake_compile(constraints_path, combined_path, overrides_path, base_path=None, attempt=False, excludes=None):
            with open(combined_path, encoding='utf-8') as f:
                requirements = f.read()
            with open(overrides_path, encoding='utf-8') as f:
                overrides = f.read()
            calls.append(
                SimpleNamespace(
                    kind='nodes' if base_path else 'base',
                    constraints_path=constraints_path,
                    requirements=requirements,
                    overrides=overrides,
                    base_path=base_path,
                )
            )
            with open(constraints_path, 'w', encoding='utf-8') as f:
                f.write(self.NODES_PINS if base_path else self.BASE_PINS)

        monkeypatch.setattr(depends, '_compile_constraints', fake_compile)
        monkeypatch.setattr(depends, 'updateProgress', lambda message: None)
        return calls

    #: What the recorder's base compile and its nodes' compile write
    BASE_PINS = 'pyjwt==2.13.0\n'
    NODES_PINS = 'alpha==1.0\n'

    @staticmethod
    def _kinds(calls):
        """Which compiles ran, in order: 'base' or 'nodes' each."""
        return [call.kind for call in calls]

    @staticmethod
    def _node(exe_dir, name, requirements, overrides=None, named=True):
        """A node folder under nodes/ with its requirements (and overrides), named by this process unless told not to."""
        folder = exe_dir / 'nodes' / name
        _write(folder / '.rrnode.sha256', 'abc\n')
        requirements_file = _write(folder / 'requirements.txt', requirements)
        if overrides is not None:
            _write(folder / 'overrides.txt', overrides)
        if named:
            depends.use_node_folders([str(folder)])
        return requirements_file

    def test_no_requirement_files_means_no_compile(self, exe_dir, compile_calls):
        path = depends.ensure_constraints()

        assert path == str(exe_dir / 'cache' / 'constraints.txt')
        assert compile_calls == []

    def test_compiles_once_then_reuses_cache(self, exe_dir, compile_calls):
        _write(exe_dir / 'ai' / 'requirements.txt', 'pyjwt\n')

        first = depends.ensure_constraints()
        second = depends.ensure_constraints()

        assert first == second == str(exe_dir / 'cache' / 'constraints.txt')
        assert self._kinds(compile_calls) == ['base']
        assert (exe_dir / 'cache' / 'combined.txt').read_text(encoding='utf-8').endswith('pyjwt\n\n')

    def test_recompiles_when_a_requirement_file_changes(self, exe_dir, compile_calls):
        req = _write(exe_dir / 'ai' / 'requirements.txt', 'pyjwt\n')
        depends.ensure_constraints()

        req.write_text('pyjwt\nrequests\n', encoding='utf-8')
        depends.ensure_constraints()

        assert self._kinds(compile_calls) == ['base', 'base']
        assert 'requests' in compile_calls[1].requirements

    def test_a_tool_waits_while_an_install_holds_the_engines_lock(self, exe_dir, compile_calls, monkeypatch):
        """A tool reading the constraints while a build installs: it compiles nothing until the install lets go
        of install.lock, so it never writes over, or removes, the side files that install is compiling from.
        """
        waiting = threading.Event()
        monkeypatch.setattr(depends, 'monitorStatus', lambda message: message.startswith('Waiting') and waiting.set())
        _write(exe_dir / 'ai' / 'requirements.txt', 'pyjwt\n')
        returned = []
        tool = threading.Thread(target=lambda: returned.append(depends.ensure_constraints()), daemon=True)

        with depends.FileLock(str(exe_dir / 'cache' / 'install.lock')):
            tool.start()
            assert waiting.wait(timeout=30)
            assert compile_calls == []

        tool.join(timeout=30)
        assert not tool.is_alive()
        assert self._kinds(compile_calls) == ['base']
        assert returned == [str(exe_dir / 'cache' / 'constraints.txt')]

    def test_the_server_names_no_node_and_compiles_the_base_alone_once(self, exe_dir, compile_calls):
        """The server runs no node: it resolves the base set, once, and a node folder under nodes/ changes nothing."""
        ai_requirements = _write(exe_dir / 'ai' / 'requirements.txt', 'pyjwt\n')
        cache = exe_dir / 'cache'

        constraints = depends.ensure_constraints()

        assert self._kinds(compile_calls) == ['base']
        assert compile_calls[0].constraints_path == str(cache / 'base-constraints.txt')
        assert compile_calls[0].requirements == f'# Source: {ai_requirements}\npyjwt\n\n'
        assert (cache / 'base-constraints.txt').read_text(encoding='utf-8') == self.BASE_PINS
        with open(constraints, encoding='utf-8') as f:
            assert f.read() == self.BASE_PINS
        keys = {name: (cache / name).read_text(encoding='utf-8') for name in ('base.hash', 'requirements.hash')}

        depends.ensure_constraints()
        assert self._kinds(compile_calls) == ['base']

        # A node a run downloaded sits under nodes/: the server did not name it, so it is no input
        self._node(exe_dir, 'llm_x', 'alpha==1\n', overrides='beta>=2\n', named=False)
        depends.ensure_constraints()

        assert self._kinds(compile_calls) == ['base']
        assert {name: (cache / name).read_text(encoding='utf-8') for name in keys} == keys
        assert 'alpha' not in (cache / 'combined.txt').read_text(encoding='utf-8')
        assert (cache / 'overrides-combined.txt').read_text(encoding='utf-8') == ''
        with open(constraints, encoding='utf-8') as f:
            assert f.read() == self.BASE_PINS

    def test_a_run_compiles_the_node_it_named_under_the_base_and_not_the_one_beside_it(self, exe_dir, compile_calls):
        """Two node folders are under nodes/ and the process names one: the other's lines are resolved by nothing."""
        _write(exe_dir / 'ai' / 'requirements.txt', 'pyjwt\n')
        mine = self._node(exe_dir, 'llm_x', 'alpha==1\n')
        self._node(exe_dir, 'llm_y', 'delta==4\n', named=False)

        depends.ensure_constraints()

        assert self._kinds(compile_calls) == ['base', 'nodes']
        base, nodes = compile_calls
        assert base.base_path is None
        assert 'alpha==1' not in base.requirements and 'delta==4' not in base.requirements
        assert nodes.requirements == f'# Source: {mine}\nalpha==1\n\n'
        assert nodes.base_path == depends._base_constraints_path() == str(exe_dir / 'cache' / 'base-constraints.txt')
        assert 'delta==4' not in (exe_dir / 'cache' / 'combined.txt').read_text(encoding='utf-8')

    def test_another_named_node_set_compiles_the_nodes_again_and_never_the_base(
        self, exe_dir, compile_calls, monkeypatch
    ):
        """The base is compiled under its own key: a process that names other nodes resolves only those."""
        _write(exe_dir / 'ai' / 'requirements.txt', 'pyjwt\n')
        self._node(exe_dir, 'llm_x', 'alpha==1\n')
        depends.ensure_constraints()
        base_key = (exe_dir / 'cache' / 'base.hash').read_text(encoding='utf-8')
        key = (exe_dir / 'cache' / 'requirements.hash').read_text(encoding='utf-8')

        # Another process: its own named set, llm_x still under nodes/
        monkeypatch.setattr(depends, '_node_folders', [])
        self._node(exe_dir, 'llm_y', 'delta==4\n')
        depends.ensure_constraints()

        assert self._kinds(compile_calls) == ['base', 'nodes', 'nodes']
        assert 'alpha==1' in compile_calls[1].requirements and 'delta==4' not in compile_calls[1].requirements
        assert 'delta==4' in compile_calls[2].requirements and 'alpha==1' not in compile_calls[2].requirements
        assert (exe_dir / 'cache' / 'base.hash').read_text(encoding='utf-8') == base_key
        assert (exe_dir / 'cache' / 'requirements.hash').read_text(encoding='utf-8') != key

    def test_the_constraints_are_the_base_lines_then_the_nodes_lines_with_an_index_named_once(
        self, exe_dir, monkeypatch
    ):
        """Each compile writes the indexes it used; the joined file names one ``--index-url``, and each option once."""
        monkeypatch.setattr(depends, 'updateProgress', lambda message: None)
        _write(exe_dir / 'ai' / 'requirements.txt', 'pyjwt\n')
        self._node(exe_dir, 'llm_x', 'alpha==1\n')
        index = '--index-url https://pypi.org/simple\n'
        torch_index = '--extra-index-url https://download.pytorch.org/whl/cu128\n'
        private_index = '--extra-index-url https://private.example.com/simple\n'

        def compile_(constraints_path, combined_path, overrides_path, base_path=None, attempt=False, excludes=None):
            with open(constraints_path, 'w', encoding='utf-8') as f:
                if base_path:
                    f.write(index + torch_index + private_index + 'alpha==1.0\n    # via -r combined\n')
                else:
                    f.write(index + torch_index + 'pyjwt==2.13.0\ncryptography==45.0.0\n')

        monkeypatch.setattr(depends, '_compile_constraints', compile_)

        constraints = depends.ensure_constraints()

        with open(constraints, encoding='utf-8') as f:
            joined = f.read()
        assert joined == (
            index
            + torch_index
            + 'pyjwt==2.13.0\ncryptography==45.0.0\n'
            + private_index
            + 'alpha==1.0\n    # via -r combined\n'
        )
        assert joined.count('--index-url ') == 1
        # The base's own file is kept as it was compiled, for the next process's nodes to resolve under
        assert (exe_dir / 'cache' / 'base-constraints.txt').read_text(encoding='utf-8') == (
            index + torch_index + 'pyjwt==2.13.0\ncryptography==45.0.0\n'
        )

    def test_a_deleted_constraints_file_is_written_again_the_nodes_recompiled_and_the_base_not(
        self, exe_dir, compile_calls
    ):
        """The constraints installs read are gone: they are made again, the base compiled only when its own file went too."""
        _write(exe_dir / 'ai' / 'requirements.txt', 'pyjwt\n')
        self._node(exe_dir, 'llm_x', 'alpha==1\n')
        constraints = depends.ensure_constraints()
        assert self._kinds(compile_calls) == ['base', 'nodes']

        os.remove(constraints)
        depends.ensure_constraints()

        assert self._kinds(compile_calls) == ['base', 'nodes', 'nodes']
        with open(constraints, encoding='utf-8') as f:
            assert f.read() == self.BASE_PINS + self.NODES_PINS

        # The base constraints gone as well: the base is compiled again, its key notwithstanding
        os.remove(constraints)
        os.remove(exe_dir / 'cache' / 'base-constraints.txt')
        depends.ensure_constraints()

        assert self._kinds(compile_calls) == ['base', 'nodes', 'nodes', 'base', 'nodes']
        with open(constraints, encoding='utf-8') as f:
            assert f.read() == self.BASE_PINS + self.NODES_PINS

    def test_a_node_folder_named_after_the_base_was_compiled_compiles_its_files_under_the_base(
        self, exe_dir, compile_calls
    ):
        """A node a run downloaded and named: its files are compiled, by themselves, and the base is not again."""
        _write(exe_dir / 'ai' / 'requirements.txt', 'pyjwt\n')
        depends.ensure_constraints()

        node_requirements = self._node(exe_dir, 'llm_x', 'alpha==1\n', overrides='beta>=2\n')
        node_overrides = exe_dir / 'nodes' / 'llm_x' / 'overrides.txt'
        constraints = depends.ensure_constraints()

        assert self._kinds(compile_calls) == ['base', 'nodes']
        assert compile_calls[1].requirements == f'# Source: {node_requirements}\nalpha==1\n\n'
        assert f'# Source: {node_overrides}\nbeta>=2\n' in compile_calls[1].overrides
        assert compile_calls[1].base_path == depends._base_constraints_path()
        combined = (exe_dir / 'cache' / 'combined.txt').read_text(encoding='utf-8')
        assert f'# Source: {node_requirements}\nalpha==1\n' in combined and 'pyjwt' in combined
        overrides = (exe_dir / 'cache' / 'overrides-combined.txt').read_text(encoding='utf-8')
        assert f'# Source: {node_overrides}\nbeta>=2\n' in overrides
        with open(constraints, encoding='utf-8') as f:
            assert f.read() == self.BASE_PINS + self.NODES_PINS

    def test_nothing_changed_compiles_nothing_again_with_a_named_node_in_the_set(self, exe_dir, compile_calls):
        """Installing the file of a node the process named adds nothing to the set: one compile of each kind."""
        _write(exe_dir / 'ai' / 'requirements.txt', 'pyjwt\n')
        node_requirements = self._node(exe_dir, 'llm_x', 'alpha==1\n')

        depends.ensure_constraints()
        depends.ensure_constraints(str(node_requirements))
        depends.ensure_constraints()

        assert self._kinds(compile_calls) == ['base', 'nodes']
        assert 'alpha==1' in (exe_dir / 'cache' / 'combined.txt').read_text(encoding='utf-8')

    @pytest.mark.parametrize('outer', [False, True], ids=['no-heartbeat-yet', 'inside-an-install'])
    def test_a_recompile_keeps_the_heartbeat_running_and_never_stops_an_outer_one(self, exe_dir, monkeypatch, outer):
        """A compile can outlast a run's startup wait: it runs a heartbeat of its own unless one is running."""
        _write(exe_dir / 'ai' / 'requirements.txt', 'pyjwt\n')
        events = []
        monkeypatch.setattr(depends, 'updateProgress', lambda message: None)
        monkeypatch.setattr(depends, '_start_heartbeat', lambda: events.append('start'))
        monkeypatch.setattr(depends, '_stop_heartbeat', lambda: events.append('stop'))
        monkeypatch.setattr(depends, '_heartbeat_thread', object() if outer else None)

        def compile_(constraints_path, *inputs, attempt=False, excludes=None):
            events.append('compile')
            with open(constraints_path, 'w', encoding='utf-8') as f:
                f.write('pyjwt==2.13.0\n')

        monkeypatch.setattr(depends, '_compile_constraints', compile_)

        depends.ensure_constraints()
        depends.ensure_constraints()  # nothing changed: no compile, no heartbeat

        assert events == (['compile'] if outer else ['start', 'compile', 'stop'])

    def test_a_side_file_that_cannot_be_removed_hides_no_refusal_and_stops_the_heartbeat(self, exe_dir, monkeypatch):
        """The cleanup of the side files failing leaves the compile's own refusal, which the caller acts on, and
        does not leave this compile's own heartbeat running.
        """
        _write(exe_dir / 'ai' / 'requirements.txt', 'pyjwt\n')
        self._node(exe_dir, 'llm_x', 'alpha==1\n')
        events = []
        monkeypatch.setattr(depends, 'updateProgress', lambda message: None)
        monkeypatch.setattr(depends, '_start_heartbeat', lambda: events.append('start'))
        monkeypatch.setattr(depends, '_stop_heartbeat', lambda: events.append('stop'))
        monkeypatch.setattr(depends, '_heartbeat_thread', None)
        monkeypatch.setattr(depends, '_conflict', lambda req_files, override_files, base_path=None, excludes=None: None)

        def nodes_compile_fails(
            constraints_path, combined_path, overrides_path, base_path=None, attempt=False, excludes=None
        ):
            # The base compiles; the nodes' compile fails with its side files written
            if base_path:
                raise RuntimeError('Failed to compile constraints')
            with open(constraints_path, 'w', encoding='utf-8') as f:
                f.write('pyjwt==2.13.0\n')

        monkeypatch.setattr(depends, '_compile_constraints', nodes_compile_fails)
        real_remove = os.remove
        refused = []

        def remove(path):
            if str(path).endswith('.tmp'):
                refused.append(os.path.basename(path))
                raise PermissionError(path)
            real_remove(path)

        monkeypatch.setattr(depends.os, 'remove', remove)

        with pytest.raises(RuntimeError, match='Failed to compile constraints'):
            depends.ensure_constraints()

        assert events == ['start', 'stop']
        # The cleanup did meet side files it could not remove
        assert refused == ['combined.txt.tmp', 'overrides-combined.txt.tmp']

    def test_a_requirement_file_gone_since_it_was_found_is_a_failed_compile(self, exe_dir, compile_calls, monkeypatch):
        """Another run replacing a node's folder can take a found file away: refused as a compile, not an OSError."""
        _write(exe_dir / 'ai' / 'requirements.txt', 'pyjwt\n')
        gone = str(exe_dir / 'nodes' / 'llm_x' / 'requirements.txt')
        monkeypatch.setattr(depends, '_find_node_requirement_files', lambda: [gone])

        with pytest.raises(Exception) as caught:
            depends.ensure_constraints()

        assert isinstance(caught.value, RuntimeError)
        assert 'llm_x' in str(caught.value)
        # The base holds no node's file and compiled; the nodes never were
        assert self._kinds(compile_calls) == ['base']
        assert not (exe_dir / 'cache' / 'combined.txt.tmp').exists()
        assert not (exe_dir / 'cache' / 'requirements.hash').exists()
        assert not (exe_dir / 'cache' / 'constraints.txt').exists()

    def test_ai_imported_from_a_source_tree_compiles_with_its_own_files_and_the_installed_one(
        self, exe_dir, tmp_path_factory, monkeypatch
    ):
        """R309: dist/server/ai is absent while `ai` is imported from packages/ai/src.

        The base compile must read the imported ai's requirements and overrides (mcp>=2
        over crewai's cap), and the nodes' compile the file being installed and the
        named node's, with those overrides and under the base: never a nodes-only set.
        Driven through depends(), the entry point every install goes through.
        """
        self._node(exe_dir, 'agent_crewai', 'crewai\n')
        source_ai = tmp_path_factory.mktemp('packages') / 'ai' / 'src' / 'ai'
        ai_requirements = _write(source_ai / 'requirements.txt', 'mcp>=2.0.0,<3\n')
        _write(source_ai / 'overrides.txt', 'mcp>=2.0.0,<3\n')
        installed = _write(tmp_path_factory.mktemp('harness') / 'requirements.txt', 'pytest\n')
        monkeypatch.setattr(depends, '_imported_ai_root', lambda: str(source_ai), raising=False)

        # Each compile's inputs, read while it runs: before a successful compile
        # they need not be at the cached paths yet
        compiled = []

        def fake_compile(constraints_path, combined_path, overrides_path, base_path=None, attempt=False, excludes=None):
            with open(combined_path, encoding='utf-8') as f:
                combined = f.read()
            with open(overrides_path, encoding='utf-8') as f:
                overrides = f.read()
            compiled.append((combined, overrides, base_path))
            with open(constraints_path, 'w', encoding='utf-8') as f:
                f.write('pytest==9.0.0\n' if base_path else 'mcp==2.1.0\n')

        monkeypatch.setattr(depends, '_compile_constraints', fake_compile)
        monkeypatch.setattr(depends, 'updateProgress', lambda message: None)
        monkeypatch.setattr(depends, 'bootstrap', lambda: None)
        monkeypatch.setattr(depends, '_install_requirements', lambda *a: None)
        monkeypatch.setattr(depends, '_apply_pywin32_hack', lambda: None)
        monkeypatch.setattr(depends, '_processed', set())

        depends.depends(str(installed))

        assert len(compiled) == 2
        # The base: the imported ai's files, no node's and not the installed file
        combined, overrides, base_path = compiled[0]
        assert base_path is None
        assert f'# Source: {ai_requirements}\n' in combined
        assert 'crewai' not in combined and f'# Source: {installed}\n' not in combined
        assert 'mcp>=2.0.0,<3' in overrides
        # The nodes: the installed file and the named node's, with ai's override, under the base
        combined, overrides, base_path = compiled[1]
        assert base_path == depends._base_constraints_path()
        assert f'# Source: {installed}\n' in combined
        assert 'crewai' in combined
        assert f'# Source: {ai_requirements}\n' not in combined
        assert 'mcp>=2.0.0,<3' in overrides
        cached = (exe_dir / 'cache' / 'overrides-combined.txt').read_text(encoding='utf-8')
        assert 'mcp>=2.0.0,<3' in cached
        # What the installs read: the whole set's requirements, and both parts' constraints
        cached_combined = (exe_dir / 'cache' / 'combined.txt').read_text(encoding='utf-8')
        assert f'# Source: {ai_requirements}\n' in cached_combined
        assert f'# Source: {installed}\n' in cached_combined
        assert 'crewai' in cached_combined
        assert (exe_dir / 'cache' / 'constraints.txt').read_text(encoding='utf-8') == 'mcp==2.1.0\npytest==9.0.0\n'

    def test_a_set_without_ai_requirements_is_refused_with_nothing_written(self, exe_dir, compile_calls, monkeypatch):
        """No `ai` is reachable and the engine's ai/ is absent: a nodes-only set is never compiled."""
        monkeypatch.setattr(depends, 'error', lambda message: None)
        self._node(exe_dir, 'agent_crewai', 'crewai\n')

        with pytest.raises(RuntimeError, match='ai requirements'):
            depends.ensure_constraints()

        assert compile_calls == []
        # The engine's lock, taken before anything is read, is all the cache holds
        assert os.listdir(exe_dir / 'cache') == ['install.lock']

    def test_a_failed_compile_leaves_the_previous_combined_and_overrides_files(self, exe_dir, monkeypatch):
        """Installs read the cached overrides; they must stay beside the constraints they were compiled with.

        A named node whose compile under the base fails: nothing in the cache changes, the base's files and
        both keys included.
        """
        monkeypatch.setattr(depends, 'updateProgress', lambda message: None)
        _write(exe_dir / 'ai' / 'requirements.txt', 'mcp>=2.0.0,<3\n')
        _write(exe_dir / 'ai' / 'overrides.txt', 'mcp>=2.0.0,<3\n')

        def compile_succeeds(constraints_path, *inputs, attempt=False, excludes=None):
            with open(constraints_path, 'w', encoding='utf-8') as f:
                f.write('mcp==2.1.0\n')

        monkeypatch.setattr(depends, '_compile_constraints', compile_succeeds)
        depends.ensure_constraints()
        cache = exe_dir / 'cache'
        previous = {name: (cache / name).read_text(encoding='utf-8') for name in sorted(os.listdir(cache))}
        assert {
            'combined.txt',
            'overrides-combined.txt',
            'constraints.txt',
            'requirements.hash',
            'base-constraints.txt',
            'base.hash',
        } <= set(previous)

        # A change whose compile fails: crewai's cap comes in, with an override of its own
        self._node(exe_dir, 'agent_crewai', 'crewai\n', overrides='mcp<2\n')
        failed = []

        def compile_fails(
            constraints_path, combined_path, overrides_path, base_path=None, attempt=False, excludes=None
        ):
            failed.append(base_path)
            raise RuntimeError('Failed to compile constraints')

        monkeypatch.setattr(depends, '_compile_constraints', compile_fails)
        with pytest.raises(RuntimeError, match='Failed to compile constraints'):
            depends.ensure_constraints()

        # The nodes' compile it was, and the probe that named the node: each under the base, which was not compiled
        assert failed == [depends._base_constraints_path()] * 2
        after = {name: (cache / name).read_text(encoding='utf-8') for name in sorted(os.listdir(cache))}
        assert after == previous

    def test_a_failed_base_compile_leaves_what_installs_read_and_no_base_key(self, exe_dir, monkeypatch):
        """The base set changes and does not resolve: the files installs read and the previous base constraints
        stay as they were, beside the key of the set they were compiled from, and the base has no key, so the
        next call compiles it again.
        """
        monkeypatch.setattr(depends, 'updateProgress', lambda message: None)
        _write(exe_dir / 'ai' / 'requirements.txt', 'mcp>=2.0.0,<3\n')
        ai_overrides = _write(exe_dir / 'ai' / 'overrides.txt', 'mcp>=2.0.0,<3\n')
        compiled = []

        def compile_(constraints_path, combined_path, overrides_path, base_path=None, attempt=False, excludes=None):
            compiled.append(base_path)
            with open(overrides_path, encoding='utf-8') as f:
                if 'mcp' not in f.read():
                    raise RuntimeError('Failed to compile constraints')
            with open(constraints_path, 'w', encoding='utf-8') as f:
                f.write('mcp==2.1.0\n')

        monkeypatch.setattr(depends, '_compile_constraints', compile_)
        depends.ensure_constraints()
        cache = exe_dir / 'cache'
        kept = (
            'combined.txt',
            'overrides-combined.txt',
            'constraints.txt',
            'requirements.hash',
            'base-constraints.txt',
        )
        previous = {name: (cache / name).read_text(encoding='utf-8') for name in kept}

        # The override goes: the base set is another, and its compile fails
        ai_overrides.unlink()
        with pytest.raises(RuntimeError, match='Failed to compile constraints'):
            depends.ensure_constraints()

        assert compiled == [None, None]
        assert {name: (cache / name).read_text(encoding='utf-8') for name in kept} == previous
        assert not (cache / 'base.hash').exists()
        assert not [name for name in os.listdir(cache) if name.endswith('.tmp')]

        # The override is back: the set is the one the kept files were compiled from, and nothing is compiled
        _write(exe_dir / 'ai' / 'overrides.txt', 'mcp>=2.0.0,<3\n')
        depends.ensure_constraints()
        assert compiled == [None, None]

    def test_a_node_replaced_while_the_constraints_compile_saves_no_key_for_the_version_hashed(
        self, exe_dir, monkeypatch
    ):
        """Another run swaps a node's folder under its own lock: constraints of v2 are never kept under v1's key."""
        monkeypatch.setattr(depends, 'updateProgress', lambda message: None)
        _write(exe_dir / 'ai' / 'requirements.txt', 'pyjwt\n')
        node_requirements = self._node(exe_dir, 'llm_x', 'shared==1\n')
        compiled = []
        base_compiles = []

        def compile_(constraints_path, combined_path, overrides_path, base_path=None, attempt=False, excludes=None):
            if not base_path:
                base_compiles.append(constraints_path)
                with open(constraints_path, 'w', encoding='utf-8') as f:
                    f.write('pyjwt==2.13.0\n')
                return
            # The other run's swap lands after this call hashed v1 and before the nodes' inputs are read
            if not compiled:
                node_requirements.write_text('shared==2\n', encoding='utf-8')
                depends._combine_requirements(depends._find_node_requirement_files(), combined_path)
            with open(combined_path, encoding='utf-8') as f:
                compiled.append('shared==2' if 'shared==2' in f.read() else 'shared==1')
            with open(constraints_path, 'w', encoding='utf-8') as f:
                f.write(compiled[-1] + '\n')

        monkeypatch.setattr(depends, '_compile_constraints', compile_)
        depends.ensure_constraints()
        assert compiled == ['shared==2']
        assert not (exe_dir / 'cache' / 'requirements.hash').exists()

        # v1 is back (a run of an owner served v1): its set is compiled, not answered from v2's constraints
        node_requirements.write_text('shared==1\n', encoding='utf-8')
        constraints = depends.ensure_constraints()

        assert compiled == ['shared==2', 'shared==1']
        # The base's files never changed: compiled once
        assert len(base_compiles) == 1
        with open(constraints, encoding='utf-8') as f:
            assert f.read() == 'pyjwt==2.13.0\nshared==1\n'

    def test_a_swap_that_fails_after_the_compile_leaves_no_key_of_the_previous_set(
        self, exe_dir, compile_calls, monkeypatch
    ):
        """The compile has replaced the constraints by then: the previous set's key must not answer for them."""
        _write(exe_dir / 'ai' / 'requirements.txt', 'pyjwt\n')
        _write(exe_dir / 'ai' / 'overrides.txt', 'pyjwt>=2\n')
        constraints = depends.ensure_constraints()
        key = exe_dir / 'cache' / 'requirements.hash'
        previous_key = key.read_text(encoding='utf-8')
        node_requirements = self._node(exe_dir, 'llm_x', 'alpha==1\n')
        real_replace = os.replace
        refuse = [True]

        def replace(source, target):
            if refuse[0] and str(target).endswith('overrides-combined.txt'):
                raise PermissionError(target)
            real_replace(source, target)

        monkeypatch.setattr(depends.os, 'replace', replace)
        with pytest.raises(PermissionError):
            depends.ensure_constraints()
        assert self._kinds(compile_calls) == ['base', 'nodes']
        # The constraints are the larger set's by now, and no key says otherwise
        with open(constraints, encoding='utf-8') as f:
            assert f.read() == self.BASE_PINS + self.NODES_PINS
        assert not key.exists()
        refuse[0] = False

        # The previous set again: its constraints were overwritten, so they are made again, not read as they
        # are from the cache. That set has no node file and its base never changed, so no compile is needed
        node_requirements.unlink()
        depends.ensure_constraints()

        assert self._kinds(compile_calls) == ['base', 'nodes']
        with open(constraints, encoding='utf-8') as f:
            assert f.read() == self.BASE_PINS
        assert key.read_text(encoding='utf-8') == previous_key


class TestInstallRequirements:
    def test_comment_only_file_is_skipped_without_installing(self, tmp_path, monkeypatch):
        req = _write(tmp_path / 'requirements.txt', '# nothing here\n\n   \n')
        monkeypatch.setattr(depends, '_start_heartbeat', lambda: pytest.fail('heartbeat must not start'))
        monkeypatch.setattr(depends, '_install_requirements_inner', lambda *a: pytest.fail('should not install'))

        depends._install_requirements(str(req), str(tmp_path / 'constraints.txt'))


class TestSatisfiedVerdict:
    """The resolve verdict outlives the process (#2089).

    ``_install_requirements`` is called once per cold process; a second call
    with the same requirements file, constraints and installed set must not
    resolve again, and any change to one of them must.
    """

    @pytest.fixture
    def env(self, exe_dir, monkeypatch):
        """A requirements file, its constraints, a fake site-packages, and a resolve recorder."""
        site = exe_dir / 'site-packages'
        (site / 'requests-2.32.4.dist-info').mkdir(parents=True)
        monkeypatch.setattr(depends, '_get_site_packages', lambda: str(site))
        monkeypatch.setattr(depends, 'updateProgress', lambda message: None)
        monkeypatch.setattr(depends, '_start_heartbeat', lambda: None)
        monkeypatch.setattr(depends, '_stop_heartbeat', lambda: None)

        resolves = []

        def fake_dry_run(requirements_path, constraints_path):
            resolves.append(requirements_path)
            return []  # everything already installed

        monkeypatch.setattr(depends, '_install_dry_run', fake_dry_run)

        return SimpleNamespace(
            req=_write(exe_dir / 'nodes' / 'demo' / 'requirements.txt', 'requests\n'),
            constraints=_write(exe_dir / 'cache' / 'constraints.txt', 'requests==2.32.4\n'),
            site=site,
            resolves=resolves,
        )

    @staticmethod
    def _cold_process(env, req=None):
        """One cold engine process: a fresh call into ``_install_requirements``."""
        depends._install_requirements(str(req or env.req), str(env.constraints))

    def test_second_process_skips_the_resolve(self, exe_dir, env):
        """The second process finds the verdict and never resolves."""
        self._cold_process(env)
        self._cold_process(env)

        assert len(env.resolves) == 1
        assert os.listdir(exe_dir / 'cache' / 'satisfied') != []

    def test_verdict_is_per_requirements_file(self, exe_dir, env):
        """Each requirements file gets its own verdict; neither shadows the other."""
        other = _write(exe_dir / 'nodes' / 'other' / 'requirements.txt', 'pyjwt\n')

        self._cold_process(env)
        self._cold_process(env, req=other)
        self._cold_process(env)
        self._cold_process(env, req=other)

        assert env.resolves == [str(env.req), str(other)]

    def test_requirements_change_reruns_the_resolve(self, env):
        """Editing the requirements file invalidates its verdict."""
        self._cold_process(env)
        env.req.write_text('requests\nhttpx\n', encoding='utf-8')
        self._cold_process(env)

        assert len(env.resolves) == 2

    def test_constraints_change_reruns_the_resolve(self, env):
        """A recompiled constraints file invalidates every verdict."""
        self._cold_process(env)
        env.constraints.write_text('requests==2.33.0\n', encoding='utf-8')
        self._cold_process(env)

        assert len(env.resolves) == 2

    def test_overrides_change_reruns_the_resolve(self, exe_dir, env):
        """A changed overrides file invalidates every verdict."""
        self._cold_process(env)
        _write(exe_dir / 'cache' / 'overrides-combined.txt', 'urllib3==2.5.0\n')
        self._cold_process(env)

        assert len(env.resolves) == 2

    def test_installed_set_change_reruns_the_resolve(self, env):
        """Any change to the installed dist-info set invalidates the verdict."""
        self._cold_process(env)
        # An upgrade, an uninstall or a manual install all rename a dist-info entry.
        (env.site / 'requests-2.32.4.dist-info').rename(env.site / 'requests-2.33.0.dist-info')
        self._cold_process(env)

        assert len(env.resolves) == 2

    def test_included_requirements_change_reruns_the_resolve(self, exe_dir, env):
        """A file pulled in through ``-r`` is part of the verdict, so editing it invalidates."""
        base = _write(exe_dir / 'nodes' / 'demo' / 'base.txt', 'pyjwt\n')
        env.req.write_text('-r base.txt\nrequests\n', encoding='utf-8')

        self._cold_process(env)
        self._cold_process(env)
        base.write_text('pyjwt\nhttpx\n', encoding='utf-8')
        self._cold_process(env)

        assert len(env.resolves) == 2

    def test_requirements_closure_follows_includes_once(self, exe_dir):
        """Nested and cyclic ``-r`` / ``-c`` includes each appear once, relative to the including file."""
        root = _write(exe_dir / 'nodes' / 'demo' / 'requirements.txt', '-r base.txt\nrequests\n')
        base = _write(exe_dir / 'nodes' / 'demo' / 'base.txt', '--constraint=../pins.txt\n-r requirements.txt\n')
        pins = _write(exe_dir / 'nodes' / 'pins.txt', 'pyjwt==2.13.0\n')

        assert depends._requirements_closure(str(root)) == [str(root), str(base), str(pins)]

    def test_requirements_closure_joins_continued_lines(self, exe_dir):
        """A ``-r`` directive split over a backslash continuation still names its target."""
        root = _write(exe_dir / 'nodes' / 'demo' / 'requirements.txt', '-r \\\n    base.txt\nrequests\n')
        base = _write(exe_dir / 'nodes' / 'demo' / 'base.txt', 'pyjwt\n')

        assert depends._requirements_closure(str(root)) == [str(root), str(base)]

    def test_non_utf8_included_file_does_not_fail_the_install(self, exe_dir, env):
        """A non-UTF-8 include is scanned, not decoded strictly: it must not fail the node."""
        (exe_dir / 'nodes' / 'demo' / 'base.txt').write_bytes(b'caf\xe9-pkg==1.0\n')
        env.req.write_text('-r base.txt\nrequests\n', encoding='utf-8')

        self._cold_process(env)
        self._cold_process(env)

        assert len(env.resolves) == 1

    def test_quoted_include_path_is_tracked(self, exe_dir, env):
        """A quoted path with a space is the file uv reads, so it belongs to the key."""
        spaced = _write(exe_dir / 'nodes' / 'demo' / 'my pins.txt', 'pyjwt\n')
        env.req.write_text('-r "my pins.txt"\nrequests\n', encoding='utf-8')

        self._cold_process(env)
        self._cold_process(env)
        spaced.write_text('pyjwt\nhttpx\n', encoding='utf-8')
        self._cold_process(env)

        assert len(env.resolves) == 2

    def test_unresolvable_include_is_never_cached(self, exe_dir, env):
        """An include this parser cannot follow degrades to resolving, never to a stale hit."""
        _write(exe_dir / 'nodes' / 'demo' / 'my pins.txt', 'pyjwt\n')
        env.req.write_text('-r my pins.txt\nrequests\n', encoding='utf-8')

        self._cold_process(env)
        self._cold_process(env)

        assert len(env.resolves) == 2
        assert depends._verdict_key(str(env.req), str(env.constraints)) is None

    def test_include_naming_a_directory_is_never_cached(self, exe_dir, env):
        """An include that is not a readable file refuses the key, like a missing one."""
        (exe_dir / 'nodes' / 'demo' / 'base.txt').mkdir(parents=True)
        env.req.write_text('-r base.txt\nrequests\n', encoding='utf-8')

        self._cold_process(env)
        self._cold_process(env)

        assert len(env.resolves) == 2
        assert depends._verdict_key(str(env.req), str(env.constraints)) is None

    def test_schema_bump_invalidates_every_verdict(self, env, monkeypatch):
        """Bumping the schema retires verdicts recorded under the old resolve semantics."""
        self._cold_process(env)
        monkeypatch.setattr(depends, '_VERDICT_SCHEMA', '2')
        self._cold_process(env)

        assert len(env.resolves) == 2

    def test_unlistable_site_packages_is_never_cached(self, env, monkeypatch):
        """A site-packages that cannot be listed refuses the key instead of hashing nothing."""
        monkeypatch.setattr(depends, '_get_site_packages', lambda: str(env.site / 'gone'))

        self._cold_process(env)
        self._cold_process(env)

        assert len(env.resolves) == 2
        assert depends._installed_fingerprint() is None
        assert depends._verdict_key(str(env.req), str(env.constraints)) is None

    def test_failed_resolve_records_no_verdict(self, exe_dir, env, monkeypatch):
        """A resolve that raises leaves nothing behind, so the next process resolves again."""

        def failing_dry_run(requirements_path, constraints_path):
            env.resolves.append(requirements_path)
            raise RuntimeError('Dependency resolution failed')

        monkeypatch.setattr(depends, '_install_dry_run', failing_dry_run)

        with pytest.raises(RuntimeError):
            self._cold_process(env)
        with pytest.raises(RuntimeError):
            self._cold_process(env)

        assert len(env.resolves) == 2
        assert not (exe_dir / 'cache' / 'satisfied').exists()

    def test_unwritable_verdict_does_not_fail_the_resolve(self, exe_dir, env):
        """The verdict is best effort: a cache that cannot be written never turns success into failure."""
        _write(exe_dir / 'cache' / 'satisfied', '')  # a file where the verdict directory must go

        self._cold_process(env)
        self._cold_process(env)

        assert len(env.resolves) == 2

    def test_install_records_the_verdict_against_the_installed_set(self, env, monkeypatch):
        """A verdict written after an install must key on the post-install site-packages."""
        pending = ['httpx']

        def dry_run_then_satisfied(requirements_path, constraints_path):
            env.resolves.append(requirements_path)
            return list(pending)

        class FakeInstall:
            """Stands in for the uv install Popen: installs one dist-info, exits 0."""

            returncode = 0
            stdout = iter(())

            def __init__(self, *args, **kwargs):
                (env.site / 'httpx-0.28.1.dist-info').mkdir()
                pending.clear()

            def wait(self):
                return 0

        monkeypatch.setattr(depends, '_install_dry_run', dry_run_then_satisfied)
        monkeypatch.setattr(depends.subprocess, 'Popen', FakeInstall)

        self._cold_process(env)  # resolves, installs httpx, records the verdict
        self._cold_process(env)  # the recorded verdict matches the installed set

        assert len(env.resolves) == 1


class TestPreinstallHooks:
    @pytest.fixture
    def plan(self, exe_dir, monkeypatch):
        """A requirements file whose resolved plan is whatever the test sets."""
        monkeypatch.setattr(depends, '_get_site_packages', lambda: str(exe_dir / 'site-packages'))
        monkeypatch.setattr(depends, 'updateProgress', lambda message: None)
        monkeypatch.setattr(depends, '_start_heartbeat', lambda: None)
        monkeypatch.setattr(depends, '_stop_heartbeat', lambda: None)
        monkeypatch.setattr(depends, 'error', lambda message: None)
        pending = []
        monkeypatch.setattr(depends, '_install_dry_run', lambda *a: list(pending))
        return SimpleNamespace(
            req=_write(exe_dir / 'nodes' / 'demo' / 'requirements.txt', 'sentence-transformers\n'),
            constraints=_write(exe_dir / 'cache' / 'constraints.txt', ''),
            pending=pending,
        )

    def test_finds_hooks_anywhere_the_globs_reach(self, exe_dir):
        _write(exe_dir / '_depends_hooks.py', 'def excludes(packages): pass\n')
        _write(exe_dir / 'nodes' / 'core' / '_depends_hooks.py', 'def excludes(packages): pass\n')
        _write(
            exe_dir / 'nodes' / 'demo' / '_depends_hooks.py', 'def excludes(packages): pass\n'
        )  # outside core, ignored
        _write(exe_dir / 'ai' / 'common' / 'torch' / '_depends_hooks.py', 'def excludes(packages): pass\n')
        _write(exe_dir / 'ai' / 'common' / 'torch' / 'requirements.txt')  # not a hook: wrong name, ignored

        found = {os.path.relpath(f, exe_dir) for f in depends._find_hook_files()}

        assert found == {
            '_depends_hooks.py',
            os.path.join('nodes', 'core', '_depends_hooks.py'),
            os.path.join('ai', 'common', 'torch', '_depends_hooks.py'),
        }

    def test_a_hook_that_refuses_blocks_before_anything_is_installed(self, plan, monkeypatch):
        """The hook lives under ai/, unrelated to the requirements file's own nodes/demo/ directory."""
        _write(
            plan.req.parents[2] / 'ai' / 'common' / 'torch' / '_depends_hooks.py',
            'def excludes(packages):\n'
            '    if "torch" in packages:\n'
            '        raise RuntimeError("never installed on a hosted engine")\n',
        )
        monkeypatch.setattr(depends.subprocess, 'Popen', lambda *a, **k: pytest.fail('nothing may be installed'))
        plan.pending[:] = ['sentence-transformers', 'torch', 'nvidia-cublas-cu12']

        with pytest.raises(RuntimeError, match='never installed on a hosted engine'):
            depends._install_requirements(str(plan.req), str(plan.constraints))

    def test_excludes_from_multiple_hooks_are_merged_into_the_real_install(self, plan, monkeypatch):
        """The dry run is not the install: excludes a hook returns bind the real uv call too.

        The two hooks live in unrelated directories — neither is an ancestor
        of the requirements file being installed, nor of each other.
        """
        monkeypatch.setattr(depends, '_uv_abs_path', lambda: 'uv')
        _write(plan.req.parents[1] / 'core' / '_depends_hooks.py', 'def excludes(packages): return ["torch"]\n')
        _write(
            plan.req.parents[2] / 'ai' / 'common' / 'torch' / '_depends_hooks.py',
            'def excludes(packages): return ["torchvision", "torchaudio"]\n',
        )
        plan.pending[:] = ['numpy']
        calls = []

        class FakeInstall:
            returncode = 0
            stdout = iter(())

            def __init__(self, args, **kwargs):
                calls.append(args)

            def wait(self):
                return 0

        monkeypatch.setattr(depends.subprocess, 'Popen', FakeInstall)

        depends._install_requirements(str(plan.req), str(plan.constraints))

        (args,) = calls
        excludes = [args[i + 1] for i, a in enumerate(args) if a == '--excludes']
        hook_excludes = [x for x in excludes if x.endswith('excludes-combined.txt')]
        assert hook_excludes, f'no hook excludes in {args}'
        path = os.path.join(depends._get_executable_dir(), hook_excludes[0])
        with open(path, encoding='utf-8') as f:
            assert set(f.read().split()) == {'torch', 'torchvision', 'torchaudio'}

    def test_an_install_shows_no_credential_in_progress_the_job_log_or_the_error(self, plan, monkeypatch):
        """The installer's own lines carry an index URL: the client's progress, error() and the raise each show it redacted."""
        monkeypatch.setattr(depends, '_uv_abs_path', lambda: 'uv')
        plan.pending[:] = ['numpy']
        progress, logged = [], []
        monkeypatch.setattr(depends, 'updateProgress', progress.append)
        monkeypatch.setattr(depends, 'error', logged.append)

        class FailingInstall:
            returncode = 1
            stdout = iter(
                [
                    'Downloading from https://ci:PASSSENTINEL@private.example.com/simple/numpy/?token=TOKSENTINEL\n',
                    'error: the index refused the request\n',
                ]
            )

            def __init__(self, args, **kwargs):
                pass

            def wait(self):
                return 1

        monkeypatch.setattr(depends.subprocess, 'Popen', FailingInstall)

        with pytest.raises(RuntimeError) as failed:
            depends._install_requirements(str(plan.req), str(plan.constraints))

        shown = progress + logged + [str(failed.value)]
        assert any('private.example.com' in text for text in progress)
        assert not any('SENTINEL' in text for text in shown), shown

    def test_an_install_copies_its_files_and_never_links_them(self, plan, monkeypatch):
        """Every package install goes through this command: copied, never linked."""
        monkeypatch.setattr(depends, '_uv_abs_path', lambda: 'uv')
        plan.pending[:] = ['numpy']
        calls = []

        class FakeInstall:
            returncode = 0
            stdout = iter(())

            def __init__(self, args, **kwargs):
                calls.append(args)

            def wait(self):
                return 0

        monkeypatch.setattr(depends.subprocess, 'Popen', FakeInstall)

        depends._install_requirements(str(plan.req), str(plan.constraints))

        (args,) = calls
        assert args[args.index('--link-mode') + 1] == 'copy' and args.count('--link-mode') == 1

    def test_no_hooks_means_no_extra_excludes(self, plan, monkeypatch):
        monkeypatch.setattr(depends, '_uv_abs_path', lambda: 'uv')
        plan.pending[:] = ['numpy']
        calls = []

        class FakeInstall:
            returncode = 0
            stdout = iter(())

            def __init__(self, args, **kwargs):
                calls.append(args)

            def wait(self):
                return 0

        monkeypatch.setattr(depends.subprocess, 'Popen', FakeInstall)

        depends._install_requirements(str(plan.req), str(plan.constraints))

        (args,) = calls
        excludes = [args[i + 1] for i, a in enumerate(args) if a == '--excludes']
        assert not [x for x in excludes if x.endswith('excludes-combined.txt')]

    def test_an_install_names_excludes_with_no_relative_form_by_their_full_path(self, plan, exe_dir, monkeypatch):
        """An excludes file on another drive than the engine (relpath raises ValueError) is named whole; the install runs."""
        monkeypatch.setattr(depends, '_uv_abs_path', lambda: 'uv')
        _write(plan.req.parents[1] / 'core' / '_depends_hooks.py', 'def excludes(packages): return ["torch"]\n')
        plan.pending[:] = ['numpy']
        calls = []

        class FakeInstall:
            """A uv install that records its command line and succeeds."""

            returncode = 0
            stdout = iter(())

            def __init__(self, args, **kwargs):
                """Record the command line the install ran."""
                calls.append(args)

            def wait(self):
                """Answer that uv succeeded."""
                return 0

        monkeypatch.setattr(depends.subprocess, 'Popen', FakeInstall)

        # Every path is on "another drive": Windows' relpath raises ValueError for two drive letters
        def no_relative_form(path, start=None):
            """Refuse a relative form, as Windows' relpath does for a path on another drive."""
            raise ValueError(f'path is on mount {path!r}, start on mount {start!r}')

        monkeypatch.setattr(depends.os.path, 'relpath', no_relative_form)

        try:
            depends._install_requirements(str(plan.req), str(plan.constraints))
        except ValueError as exc:
            pytest.fail(f'an excludes file with no relative form failed the install: {exc}')

        # Both excludes files, the engine's and the hooks', are named by their full paths
        (args,) = calls
        excludes = [args[i + 1] for i, a in enumerate(args) if a == '--excludes']
        assert excludes == [str(exe_dir / 'cache' / 'excludes.txt'), str(exe_dir / 'cache' / 'excludes-combined.txt')]


class TestDepends:
    def test_missing_requirements_file_returns_before_bootstrapping(self, tmp_path, monkeypatch):
        monkeypatch.setattr(depends, 'bootstrap', lambda: pytest.fail('bootstrap must not run'))
        monkeypatch.setattr(depends, '_ensure_constraints', lambda *a: pytest.fail('constraints must not run'))

        depends.depends(str(tmp_path / 'does-not-exist.txt'))


# =============================================================================
# Requirement lines, redaction and environment references
# =============================================================================

#: The ai package of this source tree, whose message sanitizer the resolver tail uses
_TREE_AI = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', 'ai', 'src', 'ai'))


@pytest.fixture
def site(tmp_path, monkeypatch):
    """An empty site-packages of the test's own."""
    path = tmp_path / 'site-packages'
    path.mkdir()
    monkeypatch.setattr(depends, '_get_site_packages', lambda: str(path))
    return path


class TestNormalizeLine:
    @pytest.mark.parametrize(
        ('line', 'expected'),
        [
            ('PyJWT', 'pyjwt'),
            ('  Requests >= 2.0 , <3  # http client', 'requests>=2.0,<3'),
            ('zope.interface', 'zope-interface'),
            ('Foo_Bar[Extra] == 1.0', 'foo-bar[Extra]==1.0'),
            ("torch==2.10.0+cu128;platform_system != 'Darwin'", "torch==2.10.0+cu128; platform_system != 'Darwin'"),
            (
                '--extra-index-url   https://download.pytorch.org/whl/cu128',
                '--extra-index-url https://download.pytorch.org/whl/cu128',
            ),
            ('# only a comment', None),
            ('   ', None),
        ],
    )
    def test_one_line(self, line, expected):
        assert depends._normalize_line(line) == expected

    def test_includes_are_expanded_and_comment_only_files_ask_for_nothing(self, tmp_path):
        _write(tmp_path / 'base.txt', 'pyjwt\n')
        top = _write(tmp_path / 'sub' / 'requirements.txt', '-r ../base.txt\nhttpx \\\n  >=0.27\n# done\n')
        empty = _write(tmp_path / 'empty' / 'requirements.txt', '# nothing\n\n')

        assert depends._file_lines(str(top)) == ['pyjwt', 'httpx>=0.27']
        assert depends._file_lines(str(empty)) == []

    def test_a_remote_include_is_kept_as_its_own_line_never_dropped(self, tmp_path):
        """A remote file cannot be read without fetching it: its directive must not read as covered by an empty set."""
        top = _write(tmp_path / 'requirements.txt', 'pyjwt\n-r https://example.com/more.txt\n')

        assert depends._file_lines(str(top)) == ['pyjwt', '-r https://example.com/more.txt']

    def test_a_local_include_that_is_not_there_is_kept_as_its_own_line(self, tmp_path):
        """A missing include is never read as an empty file: its directive stays part of what the file asks for."""
        top = _write(tmp_path / 'requirements.txt', 'pyjwt\n-r missing.txt\n')

        assert depends._file_lines(str(top)) == ['pyjwt', '-r missing.txt']

    def test_the_resolver_output_is_withheld_when_the_sanitizer_cannot_load(self, exe_dir):
        assert (
            depends._resolver_tail('https://u:SENTINEL@x/simple\nfailed')
            == "the resolver's output is withheld here; it is in the server's debug trace"
        )

    def test_a_failed_compile_shows_no_credential_in_its_error_or_the_job_log(self, exe_dir, monkeypatch):
        """The resolver echoes index URLs and tokens: the raise and engLib.error get the sanitized tail only."""
        monkeypatch.setattr(depends, '_imported_ai_root', lambda: _TREE_AI, raising=False)
        logged = []
        monkeypatch.setattr(depends, 'error', logged.append)
        monkeypatch.setattr(depends, 'updateProgress', lambda message: None)
        monkeypatch.setattr(depends, '_uv_available', lambda: True)
        monkeypatch.setattr(depends, '_uv_abs_path', lambda: 'uv')
        stderr = (
            'Resolving with https://builder:s3cretSENTINEL@index.example.com/simple\n'
            'because pyjwt==2.13.0 is required and you require pyjwt==1.0, we can conclude your requirements are '
            'unsatisfiable\n'
            'api_key=SENTINELSENTINEL\n'
        )
        monkeypatch.setattr(
            depends.subprocess, 'run', lambda args, **kwargs: SimpleNamespace(returncode=1, stdout='', stderr=stderr)
        )

        with pytest.raises(RuntimeError) as failed:
            depends._compile_constraints(
                str(exe_dir / 'constraints.txt'), str(exe_dir / 'combined.txt'), str(exe_dir / 'overrides.txt')
            )

        message = str(failed.value)
        assert message.startswith('Failed to compile constraints: ') and 'pyjwt' in message
        assert 'SENTINEL' not in message and 's3cret' not in message
        assert len(message) < 1200
        assert len(logged) == 1 and 'pyjwt' in logged[0]
        assert 'SENTINEL' not in logged[0] and 's3cret' not in logged[0]

    def test_a_message_shows_no_credential_of_a_line(self):
        line = '--extra-index-url https://user:t0ken@private.example.com/simple'
        assert depends._redact_line(line) == '--extra-index-url https://***@private.example.com/simple'
        assert depends._redact_line('pyjwt>=2') == 'pyjwt>=2'

    def test_a_secret_in_a_query_string_is_redacted_and_other_parameters_kept(self):
        line = 'GET https://idx.example.com/simple/x/?page=2&api_key=K3Y&token=T0K&sig=S1G#frag'
        assert (
            depends._redact_line(line)
            == 'GET https://idx.example.com/simple/x/?page=2&api_key=***&token=***&sig=***#frag'
        )


def _constraints(exe_dir):
    """A compiled constraints file in the engine cache, for a verdict key to read."""
    return _write(exe_dir / 'cache' / 'constraints.txt', 'pyjwt==2.13.0\n')


@pytest.mark.usefixtures('site')
class TestEnvironmentReferences:
    """``${VAR}`` in a requirements file, which pip and uv expand: the verdict key and the lines read follow it."""

    def test_an_env_include_pointing_elsewhere_changes_the_verdict_key(self, exe_dir, site, monkeypatch):
        """
        A satisfied verdict cannot survive the variable moving to another file.

        Reading an include through ``${VAR}`` makes a requirements file eligible for the
        satisfied-verdict cache that was not eligible before: the unexpanded path is no
        file, so the key could not be computed at all and every start resolved. Now that
        it can be computed, the question a review asked is whether the key NOTICES the
        variable moving - the key hashes file bytes, not the environment.

        It does, and this case is why: the key is built over the include CLOSURE, which is
        resolved with the variable in hand, so pointing it at a file with other contents
        puts other bytes in the key. The two halves below are the two directions that
        matter - a different file changes the key, and an unset variable refuses it
        outright rather than keying over a file nobody can read.
        """
        node = _write(exe_dir / 'ai' / 'requirements.txt', 'pyjwt\n-r ${EXTRA}.txt\n')
        _write(exe_dir / 'ai' / 'one.txt', 'httpx==0.27\n')
        _write(exe_dir / 'ai' / 'two.txt', 'httpx==0.28\n')
        constraints = _constraints(exe_dir)

        monkeypatch.setenv('EXTRA', 'one')
        first = depends._verdict_key(str(node), str(constraints))
        monkeypatch.setenv('EXTRA', 'two')
        second = depends._verdict_key(str(node), str(constraints))

        assert first is not None and second is not None
        assert first != second, 'the verdict key did not notice the include moving'

        # And with nothing to expand it to, the key is refused rather than computed over
        # a path that names no file - which is what keeps a missing include resolving
        monkeypatch.delenv('EXTRA')
        assert depends._verdict_key(str(node), str(constraints)) is None

    def test_a_variable_used_inside_an_included_file_changes_the_verdict_key(self, exe_dir, site, monkeypatch):
        """
        The scenario the review actually described, which my first case did not cover.

        My earlier case moved the variable that names the INCLUDE, so another file's bytes
        entered the key and it changed. This one leaves the include where it is and changes
        a variable the included FILE's own requirement line names:

            requirements.txt    pyjwt
                                -r ${EXTRA}.txt
            extra.txt           demo @ ${WHEEL_URL}

        Nothing on disk changes when WHEEL_URL moves from a 1.0 wheel to a 2.0 wheel, so
        every file digest is identical - and the key is built from digests. If the key does
        not change, a process that already recorded "satisfied" keeps that verdict and the
        old install stays in place, which is what the review said.

        No network: the URL is only ever text here, and nothing installs.
        """
        node = _write(exe_dir / 'ai' / 'requirements.txt', 'pyjwt\n-r ${EXTRA}.txt\n')
        _write(exe_dir / 'ai' / 'extra.txt', 'demo @ ${WHEEL_URL}\n')
        constraints = _constraints(exe_dir)
        monkeypatch.setenv('EXTRA', 'extra')

        monkeypatch.setenv('WHEEL_URL', 'file:///wheels/demo-1.0-py3-none-any.whl')
        first = depends._verdict_key(str(node), str(constraints))
        monkeypatch.setenv('WHEEL_URL', 'file:///wheels/demo-2.0-py3-none-any.whl')
        second = depends._verdict_key(str(node), str(constraints))

        assert first is not None and second is not None
        assert first != second, 'the verdict key did not notice the wheel the lines name moving'

    def test_a_variable_in_a_plain_requirements_file_changes_the_verdict_key(self, exe_dir, site, monkeypatch):
        """
        THE CONTROL that says whose bug this is: no include anywhere.

        One requirements file, no `-r` of any kind, holding `demo @ ${WHEEL_URL}`. If the
        key is stable here too, then keying on file BYTES rather than on what the lines
        MEAN is older than the include change and independent of it - the include change
        only widened which files can reach the cached verdict at all, since a file whose
        include is named by a variable used to make the key impossible to compute (the
        unexpanded path is no file) and therefore resolved every time.

        This case and the two above it are the same defect seen from three sides, which is
        why the fix belongs in what the keys cover rather than in the include handling.
        """
        node = _write(exe_dir / 'ai' / 'requirements.txt', 'pyjwt\ndemo @ ${WHEEL_URL}\n')
        constraints = _constraints(exe_dir)

        monkeypatch.setenv('WHEEL_URL', 'file:///wheels/demo-1.0-py3-none-any.whl')
        first = depends._verdict_key(str(node), str(constraints))
        monkeypatch.setenv('WHEEL_URL', 'file:///wheels/demo-2.0-py3-none-any.whl')
        second = depends._verdict_key(str(node), str(constraints))

        assert first is not None and second is not None
        assert first != second, 'the verdict key did not notice the wheel a plain line names moving'

    def test_only_the_upper_case_form_uv_expands_is_expanded(self, exe_dir, monkeypatch):
        """
        ``${VAR}`` is expanded for the names uv expands, and no others.

        uv and pip expand a requirements file's ``${VAR}`` only where the name is upper
        case, digits and underscores. A helper that also expanded a lower-case name would
        read one file while the installer read another - the cache keys would read
        ``extra.txt`` and the install would look for a file literally called
        ``${extra}.txt`` - which is the one failure mode worse than not expanding at all.
        """
        node = _write(exe_dir / 'ai' / 'requirements.txt', 'pyjwt\n-r ${extra}.txt\n')
        _write(exe_dir / 'ai' / 'extra.txt', 'httpx\n')
        monkeypatch.setenv('extra', 'extra')

        # Left exactly as written, so it is the missing include it looks like to uv
        assert depends._file_lines(str(node)) == ['pyjwt', '-r ${extra}.txt']

        # The upper-case form, the same file, is expanded
        upper = _write(exe_dir / 'ai' / 'upper.txt', 'pyjwt\n-r ${EXTRA}.txt\n')
        monkeypatch.setenv('EXTRA', 'extra')
        assert depends._file_lines(str(upper)) == ['pyjwt', 'httpx']

    def test_an_include_naming_an_environment_variable_is_read_when_it_is_set(self, exe_dir, monkeypatch):
        """Both pip and uv expand ``${VAR}`` in a requirements file, an include's path included, so
        ``-r ${EXTRA}.txt`` names a real sibling and ITS lines are part of what the file asks for.
        """
        node = _write(exe_dir / 'ai' / 'requirements.txt', 'pyjwt\n-r ${EXTRA}.txt\n')
        _write(exe_dir / 'ai' / 'extra.txt', 'httpx\n')
        monkeypatch.setenv('EXTRA', 'extra')

        assert depends._file_lines(str(node)) == ['pyjwt', 'httpx']
        # The file it names is one of the files whose digest decides a rerun
        assert str(exe_dir / 'ai' / 'extra.txt') in depends._requirements_closure(str(node))

        # UNSET, it names no file and is kept as its own line, as a missing include is
        monkeypatch.delenv('EXTRA')
        assert depends._file_lines(str(node)) == ['pyjwt', '-r ${EXTRA}.txt']


class TestLinkMode:
    """Every uv install the engine runs copies a package's files out of uv's cache: no file is ever linked to it."""

    @pytest.mark.parametrize(
        ('argv', 'expected'),
        [
            (['install', 'httpx'], ['--link-mode', 'copy']),
            (['sync', 'reqs.txt'], ['--link-mode', 'copy']),
            (['install', 'httpx', '--link-mode', 'symlink'], ['--link-mode', 'symlink']),
            (['install', 'httpx', '--link-mode=clone'], ['--link-mode=clone']),
            (['list'], []),
        ],
        ids=['install', 'sync', 'callers-own-mode', 'callers-own-mode-joined', 'not-an-install'],
    )
    def test_the_command_line_install_copies_unless_the_caller_chose(self, exe_dir, monkeypatch, argv, expected):
        ran = []
        monkeypatch.setattr(depends, 'bootstrap', lambda: None)
        monkeypatch.setattr(depends, '_ensure_constraints', lambda *a, **k: None)
        monkeypatch.setattr(depends, '_uv_available', lambda: True)
        monkeypatch.setattr(depends, '_uv_abs_path', lambda: 'uv')
        monkeypatch.setattr(
            depends.subprocess, 'run', lambda args, **kwargs: (ran.append(list(args)), SimpleNamespace(returncode=0))[1]
        )
        monkeypatch.setattr(sys, 'argv', ['depends.py', *argv])

        with pytest.raises(SystemExit):
            depends.main()

        (args,) = ran
        modes = [a for a in args if a == '--link-mode' or a.startswith('--link-mode=')]
        if not expected:
            assert modes == []
        elif expected[0] == '--link-mode':
            assert len(modes) == 1 and args[args.index('--link-mode') + 1] == expected[1]
        else:
            assert modes == expected

    def test_a_real_install_leaves_no_file_linked_to_the_cache(self, tmp_path):
        """
        The real uv, on a wheel built here, into a target of the test's own with a cache of its own: the copy mode
        leaves every installed file with one name; the link mode, the default, leaves them linked to the cache,
        which is how this check tells the two apart.
        """
        import zipfile

        if not depends._uv_available():
            pytest.skip('no uv beside this engine')
        wheels = tmp_path / 'wheels'
        wheels.mkdir()
        files = {
            'linkdemo/__init__.py': 'VALUE = 1\n',
            'linkdemo-1.0.dist-info/METADATA': 'Metadata-Version: 2.1\nName: linkdemo\nVersion: 1.0\n',
            'linkdemo-1.0.dist-info/WHEEL': 'Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n',
        }
        with zipfile.ZipFile(wheels / 'linkdemo-1.0-py3-none-any.whl', 'w') as wheel:
            for name, text in files.items():
                wheel.writestr(name, text)
            wheel.writestr(
                'linkdemo-1.0.dist-info/RECORD',
                ''.join(f'{name},,\n' for name in files) + 'linkdemo-1.0.dist-info/RECORD,,\n',
            )

        def install(mode):
            """Install the wheel into a fresh target with the given link mode; return each installed file's link count."""
            target = tmp_path / f'target-{mode}'
            result = depends.subprocess.run(
                [
                    depends._uv_abs_path(),
                    'pip',
                    'install',
                    'linkdemo',
                    '--no-index',
                    '--find-links',
                    str(wheels),
                    '--target',
                    str(target),
                    '--cache-dir',
                    str(tmp_path / 'uv-cache'),
                    '--python',
                    sys.executable,
                    *(['--link-mode', mode]),
                ],
                capture_output=True,
                text=True,
            )
            assert result.returncode == 0, result.stderr
            return {
                os.path.relpath(os.path.join(root, f), target): os.stat(os.path.join(root, f)).st_nlink
                for root, _, names in os.walk(target)
                for f in names
            }

        copied = install(depends._link_mode_args()[1])
        linked = install('hardlink')

        assert copied and all(count == 1 for count in copied.values()), copied
        assert any(count > 1 for count in linked.values()), linked


class TestConflict:
    """A compile of the named nodes that fails under the base names the node, or the two nodes, that cannot be installed."""

    @pytest.fixture
    def solver(self, exe_dir, monkeypatch):
        """
        A uv compile that refuses two pins of one package, as uv's resolver does, whether both are among the
        requirements or one is a base constraint the requirements must keep. Returns every compile as
        ``(the requirements' pins, the base constraints' pins)``, the second None for a compile under no base.

        Its failure reads as _compile_constraints() reports one: the prefix, then the resolver's last lines.
        """
        compiled = []

        def pins(path):
            with open(path, encoding='utf-8') as f:
                return sorted({line.strip() for line in f if '==' in line and not line.startswith('#')})

        def fake_compile(constraints_path, combined_path, overrides_path, base_path=None, attempt=False, excludes=None):
            solved = pins(combined_path)
            kept = pins(base_path) if base_path else None
            compiled.append((solved, kept))
            together = sorted(set(solved) | set(kept or []))
            names = [pin.split('==')[0] for pin in together]
            clashing = [pin for pin in together if names.count(pin.split('==')[0]) > 1]
            if clashing:
                raise RuntimeError(f'Failed to compile constraints: Because {" and ".join(clashing)} conflict')
            with open(constraints_path, 'w', encoding='utf-8') as f:
                f.write('\n'.join(solved) + '\n')

        monkeypatch.setattr(depends, '_compile_constraints', fake_compile)
        monkeypatch.setattr(depends, 'updateProgress', lambda message: None)
        monkeypatch.setattr(depends, '_start_heartbeat', lambda: None)
        monkeypatch.setattr(depends, '_stop_heartbeat', lambda: None)
        # The set is refused without ai's requirements among its files
        _write(exe_dir / 'ai' / 'requirements.txt', 'base==1\n')
        return compiled

    @staticmethod
    def _node(exe_dir, name, text):
        """A node a run downloaded and named: its folder under nodes/, its package digest marker, its requirements."""
        _write(exe_dir / 'nodes' / name / '.rrnode.sha256', 'digest\n')
        requirements = _write(exe_dir / 'nodes' / name / 'requirements.txt', text)
        depends.use_node_folders([str(exe_dir / 'nodes' / name)])
        return requirements

    def test_a_node_that_cannot_be_installed_with_the_engine_is_named(self, exe_dir, solver):
        """A node that needs another version of a base package does not resolve under the base, and is refused by name."""
        self._node(exe_dir, 'acme__good', 'alpha==1\n')
        self._node(exe_dir, 'acme__old_base', 'base==2\n')

        with pytest.raises(depends.RequirementsConflict) as conflict:
            depends.ensure_constraints()

        assert (
            str(conflict.value)
            == 'acme__old_base cannot be installed with the engine: Because base==1 and base==2 conflict'
        )
        # The base by itself, the two nodes together under it, then each node under it: the good one is probed and
        # not named. No base file is among those probed, so nothing is probed "without any node"
        assert solver == [
            (['base==1'], None),
            (['alpha==1', 'base==2'], ['base==1']),
            (['alpha==1'], ['base==1']),
            (['base==2'], ['base==1']),
        ]
        # Nothing the installs read was written: the base constraints alone are kept, for the next compile
        assert not (exe_dir / 'cache' / 'constraints.txt').exists()
        assert not (exe_dir / 'cache' / 'requirements.hash').exists()
        assert (exe_dir / 'cache' / 'base-constraints.txt').read_text(encoding='utf-8') == 'base==1\n'

    def test_a_node_folder_the_process_did_not_name_is_neither_compiled_nor_named(self, exe_dir, solver):
        """A folder under nodes/ that would clash with the base is no input of a process that did not name it."""
        self._node(exe_dir, 'acme__good', 'alpha==1\n')
        _write(exe_dir / 'nodes' / 'acme__old_base' / 'requirements.txt', 'base==2\n')

        constraints = depends.ensure_constraints()

        assert solver == [(['base==1'], None), (['alpha==1'], ['base==1'])]
        with open(constraints, encoding='utf-8') as f:
            assert f.read() == 'base==1\nalpha==1\n'

    def test_two_nodes_that_cannot_be_installed_together_are_named_and_the_cache_is_left_as_it_was(
        self, exe_dir, solver
    ):
        depends.ensure_constraints()
        cache = exe_dir / 'cache'
        previous = {name: (cache / name).read_text(encoding='utf-8') for name in sorted(os.listdir(cache))}
        self._node(exe_dir, 'store_a', 'shared==1\n')
        self._node(exe_dir, 'store_b', 'shared==2\n')
        self._node(exe_dir, 'store_c', 'gamma==1\n')

        with pytest.raises(depends.RequirementsConflict) as conflict:
            depends.ensure_constraints()

        assert str(conflict.value) == (
            'store_a and store_b cannot be installed together: Because shared==1 and shared==2 conflict'
        )
        # Every probe wrote only files of its own, and removed them
        after = {name: (cache / name).read_text(encoding='utf-8') for name in sorted(os.listdir(cache))}
        assert after == previous

    def test_with_twelve_node_folders_the_pairs_are_probed(self, exe_dir, solver):
        self._node(exe_dir, 'n00', 'shared==1\n')
        self._node(exe_dir, 'n01', 'shared==2\n')
        for i in range(2, 12):
            self._node(exe_dir, f'n{i:02}', f'pkg{i}==1\n')

        with pytest.raises(depends.RequirementsConflict) as conflict:
            depends.ensure_constraints()

        assert (
            str(conflict.value) == 'n00 and n01 cannot be installed together: Because shared==1 and shared==2 conflict'
        )

    def test_over_twelve_node_folders_skips_the_pair_probes(self, exe_dir, solver):
        self._node(exe_dir, 'n00', 'shared==1\n')
        self._node(exe_dir, 'n01', 'shared==2\n')
        for i in range(2, 13):
            self._node(exe_dir, f'n{i:02}', f'pkg{i}==1\n')

        with pytest.raises(RuntimeError) as failed:
            depends.ensure_constraints()

        assert not isinstance(failed.value, depends.RequirementsConflict)
        assert str(failed.value) == 'Failed to compile constraints: Because shared==1 and shared==2 conflict'
        # The base, the nodes together, then each of the 13 nodes alone: no pair
        assert len(solver) == 1 + 1 + 13
        assert all(len(solved) == 1 and kept == ['base==1'] for solved, kept in solver[2:])

    def test_probes_that_outlast_their_time_name_no_node_and_the_resolver_error_stands(
        self, exe_dir, solver, monkeypatch
    ):
        """The probes run under install.lock: past their time no further one starts."""
        clock = [0.0]
        compile_ = depends._compile_constraints

        def slow_compile(constraints_path, combined_path, overrides_path, base_path=None, attempt=False, excludes=None):
            clock[0] += 50
            return compile_(constraints_path, combined_path, overrides_path, base_path)

        monkeypatch.setattr(depends, '_compile_constraints', slow_compile)
        # depends' own view of the clock only (its lock's too), each compile taking 50s of it
        monkeypatch.setattr(depends, 'time', SimpleNamespace(monotonic=lambda: clock[0], time=lambda: clock[0]))
        # raising=False: the case runs, and fails on its assertions, on a depends that has no budget
        monkeypatch.setattr(depends, '_CONFLICT_BUDGET_SECONDS', 100, raising=False)
        self._node(exe_dir, 'store_a', 'shared==1\n')
        self._node(exe_dir, 'store_b', 'shared==2\n')
        self._node(exe_dir, 'store_c', 'gamma==1\n')

        with pytest.raises(RuntimeError) as failed:
            depends.ensure_constraints()

        assert not isinstance(failed.value, depends.RequirementsConflict)
        assert str(failed.value) == 'Failed to compile constraints: Because shared==1 and shared==2 conflict'
        # The base and the nodes together, then store_a and store_b (100s of probes): the time is up, store_c is
        # not probed, nor any pair
        assert solver == [
            (['base==1'], None),
            (['gamma==1', 'shared==1', 'shared==2'], ['base==1']),
            (['shared==1'], ['base==1']),
            (['shared==2'], ['base==1']),
        ]

    def test_a_probe_that_cannot_write_its_files_leaves_the_resolver_error(self, exe_dir, solver, monkeypatch):
        """The probes only add a name: an OSError of theirs must not replace the refusal callers act on."""
        self._node(exe_dir, 'store_a', 'shared==1\n')
        self._node(exe_dir, 'store_b', 'shared==2\n')
        probed = []

        def probe_cannot_write(req_files, override_files, base_path=None, excludes=None):
            probed.append(base_path)
            raise PermissionError('probe-combined.txt')

        monkeypatch.setattr(depends, '_probe', probe_cannot_write)

        with pytest.raises(Exception) as failed:
            depends.ensure_constraints()

        assert isinstance(failed.value, RuntimeError)
        assert str(failed.value) == 'Failed to compile constraints: Because shared==1 and shared==2 conflict'
        # The probe was reached, and was to resolve under the base
        assert probed == [depends._base_constraints_path()]

    def test_a_failure_of_the_engine_alone_names_no_node(self, exe_dir, solver):
        """An index that cannot be reached, or the engine's own files at odds, is no node's doing."""
        _write(exe_dir / 'ai' / 'requirements.txt', 'base==1\nbase==2\n')
        self._node(exe_dir, 'llm_x', 'alpha==1\n')

        with pytest.raises(RuntimeError) as failed:
            depends.ensure_constraints()

        assert not isinstance(failed.value, depends.RequirementsConflict)
        assert str(failed.value) == 'Failed to compile constraints: Because base==1 and base==2 conflict'
        # The base, compiled by itself, fails: the node is neither compiled nor probed
        assert solver == [(['base==1', 'base==2'], None)]

    def test_a_file_of_no_node_that_fails_without_any_node_names_no_node(self, exe_dir, solver, tmp_path_factory):
        """The file being installed is no base file and no node's (a test harness's): when it does not resolve
        under the base by itself, the failure is no node's doing, and no node is probed.
        """
        self._node(exe_dir, 'llm_x', 'alpha==1\n')
        harness = _write(tmp_path_factory.mktemp('harness') / 'requirements.txt', 'base==2\n')

        with pytest.raises(RuntimeError) as failed:
            depends.ensure_constraints(str(harness))

        assert not isinstance(failed.value, depends.RequirementsConflict)
        assert str(failed.value) == 'Failed to compile constraints: Because base==1 and base==2 conflict'
        # The base, the node and the harness file together under it, then the harness file without any node
        assert solver == [
            (['base==1'], None),
            (['alpha==1', 'base==2'], ['base==1']),
            (['base==2'], ['base==1']),
        ]

    def test_a_file_of_no_node_is_probed_with_each_node_and_the_node_at_odds_with_it_is_named(
        self, exe_dir, solver, tmp_path_factory
    ):
        """The file being installed resolves by itself: each node is probed with it, and the one it clashes with named."""
        self._node(exe_dir, 'llm_x', 'tool==2\n')
        harness = _write(tmp_path_factory.mktemp('harness') / 'requirements.txt', 'tool==1\n')

        with pytest.raises(depends.RequirementsConflict) as conflict:
            depends.ensure_constraints(str(harness))

        assert str(conflict.value) == 'llm_x cannot be installed with the engine: Because tool==1 and tool==2 conflict'
        assert solver[2:] == [(['tool==1'], ['base==1']), (['tool==1', 'tool==2'], ['base==1'])]

    def test_a_set_with_no_node_file_is_not_probed(self, exe_dir, solver):
        """A file under nodes/ that is in no node folder, installed and failing under the base: nothing to probe."""
        baseline = _write(exe_dir / 'nodes' / 'requirements.txt', 'base==2\n')  # the nodes root: no node folder

        with pytest.raises(RuntimeError) as failed:
            depends.ensure_constraints(str(baseline))

        assert not isinstance(failed.value, depends.RequirementsConflict)
        assert str(failed.value) == 'Failed to compile constraints: Because base==1 and base==2 conflict'
        # The base, then the installed file under it: no probe follows
        assert solver == [(['base==1'], None), (['base==2'], ['base==1'])]

    def test_a_nodes_override_is_probed_with_that_node_only(self, exe_dir, solver, monkeypatch):
        """An override file belongs to its node folder: the probe of another node does not carry it."""
        overrides_seen = []
        compile_ = depends._compile_constraints

        def compile_recording_overrides(
            constraints_path, combined_path, overrides_path, base_path=None, attempt=False, excludes=None
        ):
            with open(overrides_path, encoding='utf-8') as f:
                overrides_seen.append('beta==3' in f.read())
            return compile_(constraints_path, combined_path, overrides_path, base_path)

        monkeypatch.setattr(depends, '_compile_constraints', compile_recording_overrides)
        self._node(exe_dir, 'acme__a', 'alpha==1\n')
        _write(exe_dir / 'nodes' / 'acme__a' / 'overrides.txt', 'beta==3\n')
        self._node(exe_dir, 'acme__b', 'base==2\n')

        with pytest.raises(depends.RequirementsConflict, match='^acme__b cannot be installed with the engine: '):
            depends.ensure_constraints()

        # The base's compile does not carry it, the nodes' compile does, acme__a's probe does, acme__b's does not
        assert overrides_seen == [False, True, True, False]


class TestCacheFirst:
    """A task in a container starts offline: the wheel cache first, the network for what it lacks."""

    @pytest.fixture
    def uv(self, exe_dir, monkeypatch):
        """A stand-in for the uv compile that fails while UV_OFFLINE is set and records each call's mode."""
        modes = []

        def run(args, **kwargs):
            offline = bool(os.environ.get('UV_OFFLINE'))
            modes.append('offline' if offline else 'online')
            if offline:
                return SimpleNamespace(
                    returncode=1, stderr='hint: Packages were unavailable because the network was disabled', stdout=''
                )
            with open(args[args.index('--output-file') + 1], 'w', encoding='utf-8') as f:
                f.write('pyjwt==2.13.0\n')
            return SimpleNamespace(returncode=0, stderr='', stdout='')

        monkeypatch.setattr(depends, '_uv_available', lambda: True)
        monkeypatch.setattr(depends, '_uv_abs_path', lambda: 'uv')
        monkeypatch.setattr(depends.subprocess, 'run', run)
        monkeypatch.setattr(depends, 'updateProgress', lambda message: None)
        return modes

    def test_a_compile_the_cache_cannot_serve_is_run_again_with_the_network(self, exe_dir, uv, monkeypatch):
        monkeypatch.setenv('UV_OFFLINE', '1')
        constraints = str(exe_dir / 'constraints.txt')

        depends._compile_constraints(constraints, str(exe_dir / 'combined.txt'), str(exe_dir / 'overrides.txt'))

        assert uv == ['offline', 'online']
        assert os.path.exists(constraints)
        assert 'UV_OFFLINE' not in os.environ, 'the rest of the process does not fail the same way first'

    def test_a_compile_that_fails_with_the_network_is_not_run_again(self, exe_dir, monkeypatch):
        calls = []

        def run(args, **kwargs):
            calls.append(args)
            return SimpleNamespace(returncode=1, stderr='No solution found', stdout='')

        monkeypatch.delenv('UV_OFFLINE', raising=False)
        monkeypatch.setattr(depends, '_uv_available', lambda: True)
        monkeypatch.setattr(depends, '_uv_abs_path', lambda: 'uv')
        monkeypatch.setattr(depends.subprocess, 'run', run)
        monkeypatch.setattr(depends, 'updateProgress', lambda message: None)
        monkeypatch.setattr(depends, 'error', lambda message: None)

        with pytest.raises(RuntimeError, match='Failed to compile constraints'):
            depends._compile_constraints(str(exe_dir / 'c.txt'), str(exe_dir / 'combined.txt'), str(exe_dir / 'o.txt'))

        assert len(calls) == 1

    def test_an_install_the_cache_cannot_serve_is_run_again_with_the_network(self, exe_dir, monkeypatch):
        modes = []

        def inner(requirements_path, constraints_path):
            offline = bool(os.environ.get('UV_OFFLINE'))
            modes.append('offline' if offline else 'online')
            if offline:
                raise RuntimeError('Failed to install: a package needs to be downloaded from a registry')

        requirements = exe_dir / 'requirements.txt'
        _write(requirements, 'pyjwt\n')
        monkeypatch.setenv('UV_OFFLINE', '1')
        monkeypatch.setattr(depends, '_install_requirements_inner', inner)
        monkeypatch.setattr(depends, '_verdict_cached', lambda requirements_path, constraints_path: False)
        monkeypatch.setattr(depends, '_start_heartbeat', lambda: None)
        monkeypatch.setattr(depends, '_stop_heartbeat', lambda: None)
        monkeypatch.setattr(depends, 'updateProgress', lambda message: None)

        depends._install_requirements(str(requirements), str(exe_dir / 'constraints.txt'))

        assert modes == ['offline', 'online']

    @staticmethod
    def _dist(site, name, version, requires=(), extras=()):
        """Write a minimal .dist-info METADATA record for an installed distribution."""
        lines = ['Metadata-Version: 2.1', f'Name: {name}', f'Version: {version}']
        lines.extend(f'Provides-Extra: {extra}' for extra in extras)
        lines.extend(f'Requires-Dist: {req}' for req in requires)
        _write(site / f'{name.replace("-", "_")}-{version}.dist-info' / 'METADATA', '\n'.join(lines) + '\n')

    def test_compile_skips_uv_when_closure_is_pinned_and_installed(self, exe_dir, monkeypatch):
        site = exe_dir / 'site'
        self._dist(site, 'PyYAML', '6.0.5')
        self._dist(site, 'dep-pkg', '1.2.0', requires=('leaf-pkg>=1.0',))
        self._dist(site, 'leaf-pkg', '1.4.0')
        base = _write(
            exe_dir / 'cache' / 'base-constraints.txt',
            '--index-url https://pypi.org/simple\npyyaml==6.0.5\ndep-pkg==1.2.0\nleaf-pkg==1.4.0\n',
        )
        combined = _write(exe_dir / 'combined.txt', 'pyyaml>=6.0\ndep_pkg\n')
        overrides = _write(exe_dir / 'overrides.txt', 'mcp>=2.0.0\n')
        out = exe_dir / 'out.txt'

        monkeypatch.setattr(depends, '_get_site_packages', lambda: str(site))
        monkeypatch.setattr(depends.subprocess, 'run', lambda *a, **k: pytest.fail('uv must not be called'))

        depends._compile_constraints(str(out), str(combined), str(overrides), str(base))

        assert out.read_text(encoding='utf-8') == (
            '--index-url https://pypi.org/simple\ndep-pkg==1.2.0\nleaf-pkg==1.4.0\npyyaml==6.0.5\n'
        )

    @pytest.mark.parametrize(
        ('req_text', 'override_text'),
        [
            ('pyyaml>=99.0\n', ''),
            ('missing-pkg\n', ''),
            ('pyyaml\n', 'pyyaml>=7.0\n'),
        ],
    )
    def test_compile_still_calls_uv_for_conflict_missing_or_override(
        self, exe_dir, monkeypatch, req_text, override_text
    ):
        site = exe_dir / 'site'
        self._dist(site, 'PyYAML', '6.0.5')
        base = _write(exe_dir / 'cache' / 'base-constraints.txt', 'pyyaml==6.0.5\n')
        combined = _write(exe_dir / 'combined.txt', req_text)
        overrides = _write(exe_dir / 'overrides.txt', override_text)
        calls = []

        def fake_run(args, **kwargs):
            calls.append(args)
            return SimpleNamespace(returncode=1, stderr='No solution found', stdout='')

        monkeypatch.delenv('UV_OFFLINE', raising=False)
        monkeypatch.setattr(depends, '_get_site_packages', lambda: str(site))
        monkeypatch.setattr(depends, '_uv_available', lambda: True)
        monkeypatch.setattr(depends, '_uv_abs_path', lambda: 'uv')
        monkeypatch.setattr(depends.subprocess, 'run', fake_run)
        monkeypatch.setattr(depends, 'updateProgress', lambda message: None)
        monkeypatch.setattr(depends, 'error', lambda message: None)

        with pytest.raises(RuntimeError, match='Failed to compile constraints'):
            depends._compile_constraints(str(exe_dir / 'out.txt'), str(combined), str(overrides), str(base))

        assert len(calls) == 1

    def test_compile_uses_unpinned_installed_package_offline_without_going_online(self, exe_dir, monkeypatch):
        site = exe_dir / 'site'
        self._dist(site, 'redis', '7.2.0')
        base = _write(exe_dir / 'cache' / 'base-constraints.txt', 'pyyaml==6.0.5\n')
        combined = _write(exe_dir / 'combined.txt', 'redis>=7.1,<8\n')
        overrides = _write(exe_dir / 'overrides.txt', '')
        out = exe_dir / 'out.txt'
        calls = []

        def fake_run(args, **kwargs):
            calls.append(bool(os.environ.get('UV_OFFLINE')))
            return SimpleNamespace(returncode=1, stderr='Because redis was not found in the cache', stdout='')

        monkeypatch.setenv('UV_OFFLINE', '1')
        monkeypatch.setattr(depends, '_get_site_packages', lambda: str(site))
        monkeypatch.setattr(depends, '_uv_available', lambda: True)
        monkeypatch.setattr(depends, '_uv_abs_path', lambda: 'uv')
        monkeypatch.setattr(depends.subprocess, 'run', fake_run)
        monkeypatch.setattr(depends, 'updateProgress', lambda message: None)

        depends._compile_constraints(str(out), str(combined), str(overrides), str(base))

        assert calls == [True]
        assert os.environ.get('UV_OFFLINE') == '1'
        assert out.read_text(encoding='utf-8') == 'redis==7.2.0\n'

    def test_compile_retries_offline_on_network_error(self, exe_dir, monkeypatch):
        combined = _write(exe_dir / 'combined.txt', 'redis>=7.1,<8\n')
        overrides = _write(exe_dir / 'overrides.txt', '')
        out = exe_dir / 'out.txt'
        calls = []

        def fake_run(args, **kwargs):
            offline = '--offline' in args
            calls.append(offline)
            if not offline:
                return SimpleNamespace(
                    returncode=1, stderr='Caused by: Failed to fetch: `http://127.0.0.1:9/simple/redis/`', stdout=''
                )
            with open(args[args.index('--output-file') + 1], 'w', encoding='utf-8') as f:
                f.write('redis==7.2.0\n')
            return SimpleNamespace(returncode=0, stderr='', stdout='')

        monkeypatch.delenv('UV_OFFLINE', raising=False)
        monkeypatch.setattr(depends, '_get_site_packages', lambda: str(exe_dir / 'empty-site'))
        monkeypatch.setattr(depends, '_uv_available', lambda: True)
        monkeypatch.setattr(depends, '_uv_abs_path', lambda: 'uv')
        monkeypatch.setattr(depends.subprocess, 'run', fake_run)
        monkeypatch.setattr(depends, 'updateProgress', lambda message: None)

        depends._compile_constraints(str(out), str(combined), str(overrides))

        assert calls == [False, True]
        assert out.read_text(encoding='utf-8') == 'redis==7.2.0\n'

    def test_offline_conflict_then_unreachable_index_is_not_a_network_error(self, exe_dir, monkeypatch):
        """Offline in a container: the cache says the set conflicts, the retry online cannot reach the index.

        The failure is a plain RuntimeError, so _ensure_constraints still tries its joint resolve from the
        cache (CI's offline image install of tool_daytona failed when this was raised as _NetworkError).
        """
        combined = _write(exe_dir / 'combined.txt', 'daytona==0.140.0\n')
        overrides = _write(exe_dir / 'overrides.txt', '')
        calls = []

        def fake_run(args, **kwargs):
            offline = bool(os.environ.get('UV_OFFLINE'))
            calls.append(offline)
            if offline:
                return SimpleNamespace(
                    returncode=1, stderr='No solution found when resolving dependencies: websockets conflict', stdout=''
                )
            return SimpleNamespace(
                returncode=1,
                stderr='Caused by: Failed to fetch: `<url>` Caused by: dns error: failed to lookup address',
                stdout='',
            )

        monkeypatch.setenv('UV_OFFLINE', '1')
        monkeypatch.setattr(depends, '_get_site_packages', lambda: str(exe_dir / 'empty-site'))
        monkeypatch.setattr(depends, '_uv_available', lambda: True)
        monkeypatch.setattr(depends, '_uv_abs_path', lambda: 'uv')
        monkeypatch.setattr(depends.subprocess, 'run', fake_run)
        monkeypatch.setattr(depends, 'updateProgress', lambda message: None)
        monkeypatch.setattr(depends, 'error', lambda message: None)

        with pytest.raises(RuntimeError, match='Failed to compile constraints') as raised:
            depends._compile_constraints(str(exe_dir / 'out.txt'), str(combined), str(overrides))

        assert not isinstance(raised.value, depends._NetworkError)
        assert calls == [True, False]

    def test_ensure_constraints_skips_joint_compile_on_network_error(self, exe_dir, monkeypatch):
        _write(exe_dir / 'ai' / 'requirements.txt', 'pyjwt\n')
        env = exe_dir / 'run'
        node_dir = env / 'nodes' / 'tool_x'
        _write(node_dir / 'requirements.txt', 'redis>=7.1,<8\n')
        calls = []

        def fake_compile(constraints_path, combined_path, overrides_path, base_path=None, attempt=False):
            calls.append(os.path.basename(combined_path))
            if os.path.basename(combined_path) == 'base-combined.txt':
                with open(constraints_path, 'w', encoding='utf-8') as f:
                    f.write('pyjwt==2.13.0\n')
                return
            raise depends._NetworkError('Failed to compile constraints: Caused by: Failed to fetch: `<url>`')

        monkeypatch.setattr(depends, '_compile_constraints', fake_compile)
        monkeypatch.setattr(depends, 'updateProgress', lambda message: None)
        monkeypatch.setattr(depends, 'error', lambda message: None)
        monkeypatch.setattr(depends, '_start_heartbeat', lambda: None)
        monkeypatch.setattr(depends, '_stop_heartbeat', lambda: None)
        depends.use_environment(str(env))
        depends.use_node_folders([str(node_dir)])

        with pytest.raises(RuntimeError, match='Failed to fetch'):
            depends.ensure_constraints()

        assert calls == ['base-combined.txt', 'combined.txt.tmp.nodes']

    def test_install_node_pins_defers_error_logging_until_retries_fail(self, exe_dir, monkeypatch):
        errors = []
        cache_dir = exe_dir / 'cache'
        cache_dir.mkdir()
        target = exe_dir / 'target'
        scope = exe_dir / 'scope.txt'
        _write(scope, 'alpha==1.0\n')
        offline_succeeds = {'on': True}

        class _FakeProc:
            def __init__(self, rc, output):
                self.returncode = rc
                self.stdout = iter(output.splitlines(True))

            def wait(self):
                return self.returncode

        def fake_popen(args, **kwargs):
            if '--offline' not in args:
                return _FakeProc(1, 'Caused by: Failed to fetch: `http://127.0.0.1:9/simple/alpha/`\n')
            if offline_succeeds['on']:
                return _FakeProc(0, 'Installed 1 package\n')
            return _FakeProc(1, 'No solution found when resolving dependencies\n')

        monkeypatch.setattr(depends, '_node_install_lines', lambda _s, _t: (['alpha==1.0'], ['alpha']))
        monkeypatch.setattr(depends, '_run_cache_dir', lambda: str(cache_dir))
        monkeypatch.setattr(depends, '_get_executable_dir', lambda: str(exe_dir))
        monkeypatch.setattr(depends, '_uv_abs_path', lambda: 'uv')
        monkeypatch.setattr(depends, '_get_overrides_path', lambda: '')
        monkeypatch.setattr(depends, '_override_args', lambda _e, _o: [])
        monkeypatch.setattr(depends, '_link_mode_args', lambda: [])
        monkeypatch.setattr(depends, '_go_online', lambda _why: False)
        monkeypatch.setattr(depends, '_is_offline', lambda: False)
        monkeypatch.setattr(depends, 'updateProgress', lambda _msg: None)
        monkeypatch.setattr(depends, 'error', errors.append)
        monkeypatch.setattr(depends.subprocess, 'Popen', fake_popen)

        depends._install_node_pins(str(scope), str(target))
        assert errors == []

        offline_succeeds['on'] = False
        with pytest.raises(RuntimeError, match="Failed to install the run's node packages"):
            depends._install_node_pins(str(scope), str(target))
        assert len(errors) == 1


#: The compile itself, for the tests that run it over a stand-in for uv while a fixture records the others
_REAL_COMPILE_CONSTRAINTS = depends._compile_constraints


class TestAReaderWithoutTheLock:
    """Windows refuses to replace or remove a file that is open, so a writer of the shared base files waits out a
    process reading them without install.lock. The refusal is imitated: elsewhere the change goes through.
    """

    @staticmethod
    def _base(exe_dir, monkeypatch):
        """A base set whose key is out of date, and a uv that writes what it is asked to; returns the arguments
        of _ensure_base_constraints().
        """

        def run(args, **kwargs):
            with open(args[args.index('--output-file') + 1], 'w', encoding='utf-8') as f:
                f.write('pyjwt==2.13.0\n')
            return SimpleNamespace(returncode=0, stderr='', stdout='')

        monkeypatch.setattr(depends, '_uv_available', lambda: True)
        monkeypatch.setattr(depends, '_uv_abs_path', lambda: 'uv')
        monkeypatch.setattr(depends, 'updateProgress', lambda message: None)
        monkeypatch.setattr(depends.subprocess, 'run', run)
        _write(exe_dir / 'cache' / 'base-constraints.txt', 'pyjwt==2.0.0\n')
        _write(exe_dir / 'cache' / 'base.hash', 'the key of other base files')
        return [str(_write(exe_dir / 'ai' / 'requirements.txt', 'pyjwt\n'))], []

    @staticmethod
    def _refuse(monkeypatch, operation, name, times):
        """``os.<operation>`` is refused that many times for the file called ``name``; returns the refusals."""
        real = getattr(os, operation)
        refused = []

        def refusing(*paths):
            if os.path.basename(str(paths[-1])) == name and len(refused) < times:
                refused.append(paths)
                raise PermissionError(errno.EACCES, 'Access is denied', str(paths[-1]))
            return real(*paths)

        monkeypatch.setattr(depends.os, operation, refusing)
        return refused

    @pytest.mark.parametrize(
        ('operation', 'name'),
        [('remove', 'base.hash'), ('replace', 'base-constraints.txt'), ('replace', 'base.hash')],
        ids=['the-old-key', 'the-new-constraints', 'the-new-key'],
    )
    def test_a_base_compile_waits_for_a_reader_to_close_the_file(self, exe_dir, monkeypatch, operation, name):
        base_files, base_overrides = self._base(exe_dir, monkeypatch)
        refused = self._refuse(monkeypatch, operation, name, times=3)

        base_path = depends._ensure_base_constraints(base_files, base_overrides)

        assert len(refused) == 3
        with open(base_path, encoding='utf-8') as f:
            assert f.read() == 'pyjwt==2.13.0\n'
        assert depends._base_constraints_current(base_files, base_overrides)

    def test_a_file_that_stays_refused_is_raised_after_the_wait(self, exe_dir, monkeypatch):
        base_files, base_overrides = self._base(exe_dir, monkeypatch)
        monkeypatch.setattr(depends, '_READER_WAIT_SECONDS', 0.1)
        self._refuse(monkeypatch, 'replace', 'base-constraints.txt', times=1000)

        with pytest.raises(PermissionError):
            depends._ensure_base_constraints(base_files, base_overrides)


class TestRunEnvironment:
    """A run with a folder of its own keeps its constraints there and installs its nodes' packages into it."""

    #: What the recorder's compiles write: the base, the nodes under the base, the base and nodes together,
    #: and the nodes under that joint result
    BASE_PINS = 'pyjwt==2.13.0\n'
    NODES_PINS = 'alpha==1.0\n'
    JOINT_PINS = 'pyjwt==2.0.0\nalpha==2.0\n'
    JOINT_NODES_PINS = 'alpha==2.0\n'

    @pytest.fixture
    def run(self, exe_dir, monkeypatch):
        """An engine with ai's requirements, a run folder, a compile recorder and an install recorder.

        Each compile is recorded with its ``kind`` ('base': the base set's own; 'file': one requirements
        file's closure; 'moved': the moved base packages' closure; 'joint': any other compile given no
        constraints to keep; 'nodes': any other compiled under constraints), the requirements it read, the
        constraints it was given and their text while it ran, whether the engine's install.lock was held
        (``locked``) and which lock files were (``held``), and what UV_OFFLINE was. A kind named in ``fail`` does not resolve ('nodes-under-base' fails only
        the nodes' compile under the base constraints). Each uv install is recorded with its arguments,
        the lines of the file it was handed and whether the lock was held. A compile records too the
        packages it was told to leave out (``excludes``).
        """
        state = SimpleNamespace(
            env=exe_dir / 'run',
            cache=exe_dir / 'cache',
            site=exe_dir / 'engine-site',
            calls=[],
            installs=[],
            held=[],
            fail=set(),
            rewrite_base=None,
            base_pins=self.BASE_PINS,
            nodes_pins=self.NODES_PINS,
            joint_pins=self.JOINT_PINS,
            joint_nodes_pins=self.JOINT_NODES_PINS,
            file_pins=self.NODES_PINS,
            moved_pins='pyjwt==2.0.0\n',
        )
        closures = {'base-combined.txt': 'base', 'file-combined.txt': 'file', 'moved-combined.txt': 'moved'}

        def fake_compile(constraints_path, combined_path, overrides_path, base_path=None, attempt=False, excludes=None):
            kind = closures.get(os.path.basename(combined_path)) or ('nodes' if base_path else 'joint')
            if kind == 'nodes' and state.rewrite_base is not None:
                # Another process rewrites the shared base constraints once install.lock is released
                _write(state.cache / 'base-constraints.txt', state.rewrite_base)
            with open(combined_path, encoding='utf-8') as f:
                requirements = f.read()
            base_text = None
            if base_path:
                with open(base_path, encoding='utf-8') as f:
                    base_text = f.read()
            state.calls.append(
                SimpleNamespace(
                    kind=kind,
                    requirements=requirements,
                    base_path=base_path,
                    base_text=base_text,
                    excludes=excludes,
                    locked=bool(state.held),
                    held=list(state.held),
                    offline=os.environ.get('UV_OFFLINE'),
                )
            )
            under_base = kind == 'nodes' and os.path.basename(base_path).startswith('base-constraints.')
            if kind in state.fail or (under_base and 'nodes-under-base' in state.fail):
                raise RuntimeError('Failed to compile constraints: no solution found')
            if kind == 'nodes':
                pins = state.nodes_pins if under_base else state.joint_nodes_pins
            else:
                pins = getattr(state, f'{kind}_pins')
            with open(constraints_path, 'w', encoding='utf-8') as f:
                f.write(pins)

        class FakeInstall:
            returncode = 0
            stdout = iter(())

            def __init__(self, args, **kwargs):
                with open(args[args.index('-r') + 1], encoding='utf-8') as f:
                    state.installs.append(
                        SimpleNamespace(args=args, lines=f.read().splitlines(), locked=bool(state.held))
                    )

            def wait(self):
                return 0

        class TrackedLock(depends.FileLock):
            """The engine's install.lock, its holding recorded in ``held``."""

            def __enter__(self):
                entered = super().__enter__()
                state.held.append(self.lock_path)
                return entered

            def __exit__(self, *args):
                state.held.remove(self.lock_path)
                return super().__exit__(*args)

        monkeypatch.setattr(depends, 'FileLock', TrackedLock)
        monkeypatch.setattr(depends, '_apply_pywin32_hack', lambda: None)
        monkeypatch.setattr(depends, '_compile_constraints', fake_compile)
        monkeypatch.setattr(depends.subprocess, 'Popen', FakeInstall)
        monkeypatch.setattr(depends, '_get_site_packages', lambda: str(state.site))
        monkeypatch.setattr(depends, '_uv_abs_path', lambda: 'uv')
        monkeypatch.setattr(depends, 'bootstrap', lambda: None)
        monkeypatch.setattr(depends, 'updateProgress', lambda message: None)
        monkeypatch.setattr(depends, 'error', lambda message: None)
        monkeypatch.setattr(depends, '_start_heartbeat', lambda: None)
        monkeypatch.setattr(depends, '_stop_heartbeat', lambda: None)
        monkeypatch.setattr(depends, '_processed', set())
        state.ai_requirements = _write(exe_dir / 'ai' / 'requirements.txt', 'pyjwt\n')
        return state

    @staticmethod
    def _node(run, name, requirements='alpha\n'):
        """A node folder of the run, under its own nodes/, named by this process; returns its requirements file."""
        folder = run.env / 'nodes' / name
        requirements_file = _write(folder / 'requirements.txt', requirements)
        depends.use_node_folders([str(folder)])
        return requirements_file

    @staticmethod
    def _installed(site, name, version):
        """A distribution installed in a site-packages folder: its dist-info with the metadata uv writes."""
        folder = f'{name.replace("-", "_")}-{version}.dist-info'
        _write(site / folder / 'METADATA', f'Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n')

    @staticmethod
    def _kinds(run):
        """Which compiles ran, in order."""
        return [call.kind for call in run.calls]

    def test_the_runs_constraints_key_and_combined_files_are_under_its_cache_and_the_shared_cache_keeps_the_base(
        self, run
    ):
        """With an environment the run's files are written under <env>/cache; the shared cache holds the base files
        only, beside the engine's lock.
        """
        depends.use_environment(str(run.env))
        node_requirements = self._node(run, 'llm_x')

        constraints = depends.ensure_constraints()

        env_cache = run.env / 'cache'
        assert constraints == str(env_cache / 'constraints.txt')
        assert (env_cache / 'constraints.txt').read_text(encoding='utf-8') == self.BASE_PINS + self.NODES_PINS
        assert (env_cache / 'requirements.hash').read_text(encoding='utf-8') != ''
        assert 'alpha' in (env_cache / 'combined.txt').read_text(encoding='utf-8')
        assert (env_cache / 'overrides-combined.txt').exists()
        # Beside the base set's own files, the snapshot of it this run resolved under, named for its content
        # The content is the shared file's bytes: text mode writes them with CRLF on Windows
        stored = (run.cache / 'base-constraints.txt').read_bytes()
        snapshot = f'base-constraints.{hashlib.sha256(stored).hexdigest()[:16]}.txt'
        assert sorted(os.listdir(run.cache)) == [
            'base-combined.txt',
            snapshot,
            'base-constraints.txt',
            'base-overrides.txt',
            'base.hash',
            'install.lock',
        ]
        assert (run.cache / snapshot).read_bytes() == stored
        assert (run.cache / snapshot).read_text(encoding='utf-8') == self.BASE_PINS
        assert depends.target_dir() == str(run.env / 'site-libs')
        # A node's verdict is the run's; that of a file of no node of the run stays shared
        assert depends._verdict_path(str(node_requirements)).startswith(str(env_cache / 'satisfied'))
        assert depends._verdict_path(str(run.ai_requirements)).startswith(str(run.cache / 'satisfied'))

    def test_a_run_keeps_reading_the_base_it_resolved_under_after_another_process_rewrites_it(self, run):
        """The shared base constraints can change once install.lock is released: the run reads its own copy (#4521)."""
        depends.use_environment(str(run.env))
        self._node(run, 'llm_x')
        self._installed(run.site, 'pyjwt', '2.4.0')
        run.rewrite_base = 'pyjwt==2.0.0\n'
        run.fail.add('nodes-under-base')

        depends.ensure_constraints()

        # The nodes' compile was handed the base as it was under the lock
        under_base = next(call for call in run.calls if call.kind == 'nodes')
        assert under_base.base_text == self.BASE_PINS
        own = run.env / 'cache' / 'base-constraints.txt'
        assert own.read_text(encoding='utf-8') == self.BASE_PINS
        # And so is what compares the run's pins with the base's: pyjwt moved from 2.4.0, not from the rewritten 2.0.0
        assert depends._moved_base_pins() == ['pyjwt==2.0.0']
        assert not (run.env / 'cache' / 'base-constraints.txt.tmp').exists()

    @pytest.mark.parametrize('change', ['rewritten', 'being-rewritten', 'other-inputs'])
    def test_a_base_that_changes_while_it_is_copied_without_the_lock_is_read_again_under_it(
        self, run, monkeypatch, change
    ):
        """Another process swaps the shared file during the lock-free read: what was read is dropped (#4521).

        ``rewritten``: a compile of the same inputs finishes inside the read, so the key matches before and after.
        ``being-rewritten``: a compile is under way, its new file in place and its key not yet saved.
        ``other-inputs``: a process with other base files saved its key after the read.
        """
        depends.use_environment(str(run.env))
        self._node(run, 'llm_x')
        depends.ensure_constraints()
        (run.env / 'cache' / 'base-constraints.txt').unlink()
        run.calls.clear()
        shared = run.cache / 'base-constraints.txt'
        key_file = run.cache / 'base.hash'
        key = key_file.read_text(encoding='utf-8')
        real_open = open
        read_started = []
        changed = []

        def change_the_shared_file():
            aside = run.cache / 'other-process.tmp'
            _write(aside, 'pyjwt==2.0.0\n')
            os.replace(aside, shared)
            if change == 'being-rewritten':
                key_file.unlink()
            elif change == 'other-inputs':
                _write(key_file, 'the key of other base files')

        def read_then_change(path, *args, **kwargs):
            if read_started or str(path) != str(shared) or args != ('rb',):
                return real_open(path, *args, **kwargs)
            # The reader gets the old content, and the new file takes the name before it checks what it read. The
            # old one is closed first: Windows refuses to replace an open file (see TestAReaderWithoutTheLock)
            read_started.append(path)
            with real_open(path, 'rb') as handle:
                old = handle.read()
            change_the_shared_file()
            changed.append(path)
            return io.BytesIO(old)

        monkeypatch.setattr(depends, 'open', read_then_change, raising=False)
        locks = []

        class _RecordingLock(depends.FileLock):
            def __enter__(self):
                locks.append(self.lock_path)
                return super().__enter__()

        monkeypatch.setattr(depends, 'FileLock', _RecordingLock)

        depends.ensure_constraints()

        assert changed, 'the shared file was not changed under a read without the lock'
        assert locks == [str(run.cache / 'install.lock')]
        # The run holds what was read under the lock: a new compile when the key no longer matched, else the
        # file the other process left
        expected = 'pyjwt==2.0.0\n' if change == 'rewritten' else self.BASE_PINS
        assert (run.env / 'cache' / 'base-constraints.txt').read_text(encoding='utf-8') == expected
        assert next(call for call in run.calls if call.kind == 'nodes').base_text == expected
        assert key_file.read_text(encoding='utf-8') == key

    def test_a_base_that_is_current_is_copied_without_the_lock(self, run, monkeypatch):
        """Nothing changes under the read: the run takes its copy and never waits for install.lock."""
        depends.use_environment(str(run.env))
        self._node(run, 'llm_x')
        depends.ensure_constraints()
        (run.env / 'cache' / 'base-constraints.txt').unlink()

        def no_lock(path):
            raise AssertionError(f'install.lock must not be taken: {path}')

        monkeypatch.setattr(depends, 'FileLock', no_lock)

        depends.ensure_constraints()

        assert (run.env / 'cache' / 'base-constraints.txt').read_text(encoding='utf-8') == self.BASE_PINS

    def test_a_run_cache_without_its_copy_of_the_base_is_compiled_again(self, run):
        """A cache an earlier engine wrote holds no copy: it is not up to date, so the copy is taken (#4521)."""
        depends.use_environment(str(run.env))
        self._node(run, 'llm_x')
        depends.ensure_constraints()
        (run.env / 'cache' / 'base-constraints.txt').unlink()
        run.calls.clear()

        depends.ensure_constraints()

        assert 'nodes' in self._kinds(run)
        assert (run.env / 'cache' / 'base-constraints.txt').read_text(encoding='utf-8') == self.BASE_PINS

    def test_the_base_is_named_to_uv_from_the_engines_cache_not_the_runs_folder(self, run):
        """The resolver splits ``--constraints`` on spaces, which a run's folder may hold."""
        run.env = run.env.parent / 'run folder'
        depends.use_environment(str(run.env))
        self._node(run, 'llm_x')

        depends.ensure_constraints()

        under_base = next(call for call in run.calls if call.kind == 'nodes')
        assert os.path.dirname(under_base.base_path) == str(run.cache)
        assert ' ' not in depends._uv_relpath(under_base.base_path, depends._get_executable_dir())

    def test_without_an_environment_everything_stays_in_the_shared_cache(self, run):
        """No use_environment: the constraints, the key and the verdicts are where they were, and there is no target."""
        node_requirements = self._node(run, 'llm_x')

        constraints = depends.ensure_constraints()

        assert constraints == str(run.cache / 'constraints.txt')
        assert (run.cache / 'requirements.hash').exists()
        assert (run.cache / 'combined.txt').exists()
        assert depends._verdict_path(str(node_requirements)).startswith(str(run.cache / 'satisfied'))
        assert depends.target_dir() is None
        assert not (run.env / 'cache').exists()

    def test_install_nodes_without_an_environment_is_refused(self, run):
        """install_nodes has no folder to install into until use_environment named one."""
        with pytest.raises(RuntimeError, match='use_environment'):
            depends.install_nodes()

        assert run.calls == [] and run.installs == []

    def test_nodes_that_resolve_under_the_base_are_compiled_once_under_it(self, run):
        """One base compile, one node compile under the base constraints; the run's constraints are base then nodes."""
        depends.use_environment(str(run.env))
        self._node(run, 'llm_x')

        depends.install_nodes()

        assert self._kinds(run) == ['base', 'nodes']
        # Under a snapshot of the base constraints that nothing rewrites
        assert os.path.basename(run.calls[1].base_path).startswith('base-constraints.')
        assert run.calls[1].base_path != str(run.cache / 'base-constraints.txt')
        assert run.calls[1].base_text == self.BASE_PINS
        assert 'alpha' in run.calls[1].requirements and 'pyjwt' not in run.calls[1].requirements
        constraints = (run.env / 'cache' / 'constraints.txt').read_text(encoding='utf-8')
        assert constraints == self.BASE_PINS + self.NODES_PINS
        assert run.installs == [], "the nodes' own packages are installed when a node asks, not here"
        assert depends._processed == set(), 'no node file is marked done'

    def test_a_second_run_compiles_its_nodes_and_never_the_base_and_an_unchanged_one_compiles_nothing(self, run):
        """The base key is shared and current, so another run compiles its nodes only; the run's own key stops a repeat."""
        depends.use_environment(str(run.env))
        self._node(run, 'llm_x')
        depends.install_nodes()

        depends.install_nodes()
        depends.ensure_constraints()

        assert self._kinds(run) == ['base', 'nodes']
        assert run.installs == []

        depends.use_environment(str(run.env.parent / 'run2'))
        depends.install_nodes()

        assert self._kinds(run) == ['base', 'nodes', 'nodes']

    def test_a_run_with_no_node_compiles_only_the_base_and_installs_nothing(self, run):
        """No node folder named: the base set is brought up to date, nothing is resolved for the run and uv installs nothing."""
        depends.use_environment(str(run.env))

        depends.install_nodes()

        assert self._kinds(run) == ['base']
        assert not (run.env / 'cache' / 'constraints.txt').exists()
        assert run.installs == []

    def test_nodes_that_do_not_resolve_under_the_base_are_resolved_with_the_base_files(self, run):
        """The joint compile keeps no constraints and reads both sets; its result is the run's constraints,
        and the nodes' closure is then compiled under it.
        """
        depends.use_environment(str(run.env))
        self._node(run, 'llm_x')
        run.fail.add('nodes-under-base')

        depends.install_nodes()

        assert self._kinds(run) == ['base', 'nodes', 'joint', 'nodes']
        joint, closure = run.calls[2], run.calls[3]
        assert joint.base_path is None
        assert 'pyjwt' in joint.requirements and 'alpha' in joint.requirements
        assert (run.env / 'cache' / 'constraints.txt').read_text(encoding='utf-8') == self.JOINT_PINS
        assert closure.base_text == self.JOINT_PINS
        assert 'alpha' in closure.requirements and 'pyjwt' not in closure.requirements
        # The engine holds no pyjwt, so no base package it has loaded was moved: nothing is installed
        assert run.installs == []
        assert not (run.env / 'cache' / 'moved.txt').exists()
        # The base the other processes install against is untouched
        assert (run.cache / 'base-constraints.txt').read_text(encoding='utf-8') == self.BASE_PINS
        assert sorted(name for name in os.listdir(run.env / 'cache') if name.endswith(('.tmp', '.joint'))) == []

    def _real_compile_over_uv(self, run, monkeypatch, joint_resolves=True):
        """Run every compile but the base set's own through the real one, over a stand-in for uv.

        The stand-in fails the nodes' compile under the base constraints; the joint compile (the base files
        and the nodes' together) resolves or not as asked, and the nodes' compile under its result resolves.

        Returns:
            ``(logged, failures)``: what ``error`` was given, and the arguments of each compile that failed.
        """
        logged = []
        failures = []

        def fake_uv(args, **kwargs):
            # uv pip compile <requirements> --output-file <constraints> ... [--constraints <kept>]
            constraints_path = args[args.index('--output-file') + 1]
            kept = args[args.index('--constraints') + 1] if '--constraints' in args else None
            under_base = bool(kept) and os.path.basename(kept).startswith('base-constraints.')
            if under_base or (kept is None and not joint_resolves):
                failures.append(args)
                return SimpleNamespace(returncode=1, stdout='', stderr='  x No solution found: alpha wants pyjwt<2.1\n')
            with open(constraints_path, 'w', encoding='utf-8') as f:
                f.write(self.JOINT_PINS if kept is None else self.JOINT_NODES_PINS)
            return SimpleNamespace(returncode=0, stdout='', stderr='')

        # The base set's own compile stays the recorder's; every later one is the real compile over the stand-in
        recorder = depends._compile_constraints

        def compile_(constraints_path, combined_path, overrides_path, base_path=None, **options):
            if os.path.basename(combined_path) == 'base-combined.txt':
                return recorder(constraints_path, combined_path, overrides_path, base_path)
            return _REAL_COMPILE_CONSTRAINTS(constraints_path, combined_path, overrides_path, base_path, **options)

        monkeypatch.setattr(depends, '_compile_constraints', compile_)
        monkeypatch.setattr(depends, '_uv_available', lambda: True)
        monkeypatch.setattr(depends.subprocess, 'run', fake_uv)
        monkeypatch.setattr(depends, 'error', logged.append)
        monkeypatch.setattr(depends, '_conflict', lambda req_files, override_files, base_path=None, excludes=None: None)
        monkeypatch.delenv('UV_OFFLINE', raising=False)
        return logged, failures

    def test_a_run_that_resolves_with_the_base_files_reports_no_error(self, run, monkeypatch):
        """The nodes' compile under the base fails and the joint one succeeds: the run's status holds no error.

        A node whose package wants another version than the base's (Daytona's websockets) is resolved with
        the base files and installed; the failed first compile was logged as an error of a run that then
        started and worked.
        """
        logged, failures = self._real_compile_over_uv(run, monkeypatch)
        depends.use_environment(str(run.env))
        self._node(run, 'llm_x')

        depends.install_nodes()

        # The first compile did fail, and the run resolved with the base files
        assert len(failures) == 1
        assert (run.env / 'cache' / 'constraints.txt').read_text(encoding='utf-8') == self.JOINT_PINS
        assert logged == []

    def test_a_joint_compile_that_fails_is_logged_as_the_error_it_is(self, run, monkeypatch):
        """The fallback fails too: its failure is the run's error, logged once; the attempt before it is not."""
        logged, failures = self._real_compile_over_uv(run, monkeypatch, joint_resolves=False)
        depends.use_environment(str(run.env))
        self._node(run, 'llm_x')

        with pytest.raises(RuntimeError, match='Failed to compile constraints'):
            depends.install_nodes()

        assert len(failures) == 2
        assert len(logged) == 1 and logged[0].startswith('Failed to compile constraints: ')

    def test_a_compile_with_no_fallback_is_logged_as_the_error_it_is(self, run, monkeypatch):
        """No folder of its own, so nothing resolves again: the nodes' failed compile under the base is logged."""
        logged, failures = self._real_compile_over_uv(run, monkeypatch)
        self._node(run, 'llm_x')

        with pytest.raises(RuntimeError, match='Failed to compile constraints'):
            depends.ensure_constraints()

        assert len(failures) == 1
        assert len(logged) == 1 and logged[0].startswith('Failed to compile constraints: ')

    def test_a_joint_compile_that_fails_names_the_node_the_probes_found(self, run, monkeypatch):
        """Neither under the base nor with it: the node is refused by name, probed with no base constraints."""
        depends.use_environment(str(run.env))
        node_requirements = self._node(run, 'llm_x')
        run.fail.update({'nodes-under-base', 'joint'})
        probed = []

        def fake_conflict(req_files, override_files, base_path=None, excludes=None):
            probed.append((req_files, base_path))
            return 'llm_x cannot be installed with the engine: no solution found'

        monkeypatch.setattr(depends, '_conflict', fake_conflict)

        with pytest.raises(depends.RequirementsConflict, match='llm_x cannot be installed with the engine'):
            depends.install_nodes()

        assert probed == [([str(run.ai_requirements), str(node_requirements)], None)]
        assert not (run.env / 'cache' / 'constraints.txt').exists()
        assert not (run.env / 'cache' / 'requirements.hash').exists()
        assert run.installs == []

    def test_a_joint_compile_that_fails_with_no_node_named_raises_the_resolver_error(self, run, monkeypatch):
        """The probes name nothing: the joint compile's own RuntimeError is what the caller gets."""
        depends.use_environment(str(run.env))
        self._node(run, 'llm_x')
        run.fail.update({'nodes-under-base', 'joint'})
        monkeypatch.setattr(depends, '_conflict', lambda req_files, override_files, base_path=None, excludes=None: None)

        with pytest.raises(RuntimeError, match='Failed to compile constraints') as failed:
            depends.install_nodes()

        assert type(failed.value) is RuntimeError
        assert self._kinds(run) == ['base', 'nodes', 'joint']
        assert run.installs == []

    def test_the_probes_after_a_failed_joint_compile_leave_out_what_it_left_out(self, run, exe_dir):
        """The probe that looks for a node to blame resolves what the joint compile resolved: with torch left
        out under a model server, or it fails for torch (with no network: its CUDA packages) and blames nothing.
        """
        depends.use_environment(str(run.env))
        self._node(run, 'llm_x')
        run.fail.update({'nodes-under-base', 'joint'})
        _write(exe_dir / '_depends_hooks.py', 'def excludes(packages): return ["torch"]\n')

        with pytest.raises(RuntimeError, match='Failed to compile constraints'):
            depends.install_nodes()

        # The joint compile, then the probe of the files of no node alone
        assert self._kinds(run) == ['base', 'nodes', 'joint', 'joint']
        assert [call.excludes for call in run.calls] == [None, None, ['torch'], ['torch']]

    def test_only_what_the_engine_lacks_is_installed_into_the_runs_own_folder(self, run, exe_dir, monkeypatch):
        """A node's file, when the node asks: its closure is compiled under the run's constraints; a pin the
        engine holds at that version is dropped, as is an excluded name; another version and a new package
        are installed, with --no-deps, into <env>/site-libs, never through the shared install.
        """
        depends.use_environment(str(run.env))
        node_requirements = self._node(run, 'llm_x')
        _write(exe_dir / '_depends_hooks.py', 'def excludes(packages): return ["Hooked_Pkg"]\n')
        self._installed(run.site, 'Same_Pkg', '1.0')
        self._installed(run.site, 'other', '1.0')
        run.file_pins = (
            '--index-url https://pypi.org/simple\n'
            'same-pkg==1.0\n'
            '    # via alpha\n'
            'other==2.0\n'
            'fresh==3.0\n'
            'opencv-python==4.10.0\n'
            'hooked-pkg==1.0\n'
        )
        monkeypatch.setattr(depends, '_install_requirements', lambda *a: pytest.fail('not the shared install'))

        depends.depends(str(node_requirements))

        env_cache = run.env / 'cache'
        assert self._kinds(run) == ['base', 'nodes', 'file']
        closure = run.calls[2]
        assert closure.base_path == str(env_cache / 'constraints.txt')
        assert closure.requirements == f'# Source: {node_requirements}\nalpha\n\n'
        assert (env_cache / 'file-constraints.txt').read_text(encoding='utf-8') == run.file_pins
        # Under the engine's lock only the base set; the run's resolve and install with it released
        assert [call.locked for call in run.calls] == [True, False, False]
        (install,) = run.installs
        assert install.locked is False
        assert str(node_requirements) in depends._processed
        assert install.lines == ['--index-url https://pypi.org/simple', 'other==2.0', 'fresh==3.0']
        args = install.args
        assert args[:3] == ['uv', 'pip', 'install']
        assert '--no-deps' in args
        assert args[args.index('--target') + 1] == str(run.env / 'site-libs')
        assert args[args.index('--link-mode') + 1] == 'copy'
        assert args[args.index('--index-strategy') + 1] == 'unsafe-best-match'

    def test_a_file_whose_packages_the_engine_holds_runs_no_install(self, run):
        """Every pin of the run's node closure is in the engine's site-packages at its version:
        neither a file closure compile nor uv pip install is run.
        """
        depends.use_environment(str(run.env))
        node_requirements = self._node(run, 'llm_x')
        self._installed(run.site, 'alpha', '1.0')

        depends.depends(str(node_requirements))

        assert self._kinds(run) == ['base', 'nodes']
        assert run.installs == []

    def test_a_file_with_no_requirement_line_compiles_no_closure_and_installs_nothing(self, run):
        """Comments only: the file is done without a closure compile or an install."""
        depends.use_environment(str(run.env))
        node_requirements = self._node(run, 'llm_x', '# nothing here\n\n')

        depends.depends(str(node_requirements))

        assert 'file' not in self._kinds(run)
        assert run.installs == []
        assert str(node_requirements) in depends._processed

    def test_a_file_installed_once_is_not_resolved_or_installed_again(self, run, monkeypatch):
        """The file is marked done by its own install: a second depends() neither compiles nor installs."""
        depends.use_environment(str(run.env))
        node_requirements = self._node(run, 'llm_x')
        depends.depends(str(node_requirements))
        compiled, installed = len(run.calls), len(run.installs)
        assert installed == 1
        monkeypatch.setattr(depends, 'bootstrap', lambda: pytest.fail('a done file must not reach the install'))

        depends.depends(str(node_requirements))

        assert (len(run.calls), len(run.installs)) == (compiled, installed)

    def test_a_base_package_the_joint_resolve_moved_is_installed_with_what_it_newly_depends_on(self, run):
        """The engine holds pyjwt at the base's version and the joint result pins another: install_nodes
        writes its pin, the whole line with the marker, to moved.txt, compiles that under the run's
        constraints and installs the closure, a dependency only the run's constraints name included,
        into the run's folder. The nodes' own closure (alpha) is not installed.
        """
        depends.use_environment(str(run.env))
        self._node(run, 'llm_x')
        self._installed(run.site, 'PyJWT', '2.13.0')
        run.fail.add('nodes-under-base')
        run.joint_pins = "pyjwt==2.0.0 ; python_version >= '3.8'\nnewdep==1.0\nalpha==2.0\n"
        run.moved_pins = '--index-url https://pypi.org/simple\npyjwt==2.0.0\nnewdep==1.0\n    # via pyjwt\n'

        depends.install_nodes()

        env_cache = run.env / 'cache'
        assert (env_cache / 'moved.txt').read_text(encoding='utf-8') == "pyjwt==2.0.0 ; python_version >= '3.8'\n"
        assert self._kinds(run) == ['base', 'nodes', 'joint', 'nodes', 'moved']
        moved = run.calls[4]
        assert moved.base_path == str(env_cache / 'constraints.txt') and moved.base_text == run.joint_pins
        assert "pyjwt==2.0.0 ; python_version >= '3.8'" in moved.requirements
        assert 'newdep' not in moved.requirements and 'alpha' not in moved.requirements
        assert (env_cache / 'moved-constraints.txt').read_text(encoding='utf-8') == run.moved_pins
        (install,) = run.installs
        assert install.lines == ['--index-url https://pypi.org/simple', 'pyjwt==2.0.0', 'newdep==1.0']
        assert '--no-deps' in install.args
        assert install.args[install.args.index('--target') + 1] == str(run.env / 'site-libs')
        assert depends._processed == set()

    def test_nodes_resolved_under_the_base_install_nothing(self, run):
        """No joint resolve: the constraints' base part is the base's own, so no base pin counts as moved,
        even one the engine holds at another version than the base pins.
        """
        depends.use_environment(str(run.env))
        self._node(run, 'llm_x')
        self._installed(run.site, 'pyjwt', '2.0.0')

        depends.install_nodes()

        assert self._kinds(run) == ['base', 'nodes']
        assert run.installs == []
        assert not (run.env / 'cache' / 'moved.txt').exists()

    def test_a_moved_base_package_the_engine_does_not_hold_is_not_installed(self, run):
        """Of two base packages the joint resolve moved, only the one in the engine's site-packages is a moved
        pin; a name only the run's constraints hold (alpha) is none either.
        """
        depends.use_environment(str(run.env))
        self._node(run, 'llm_x')
        self._installed(run.site, 'pyjwt', '2.13.0')
        self._installed(run.site, 'alpha', '0.1')
        run.fail.add('nodes-under-base')
        # The base pins both and the joint result moves both; requests is installed nowhere yet
        run.base_pins = 'pyjwt==2.13.0\nrequests==2.32.4\n'
        run.joint_pins = 'pyjwt==2.0.0\nrequests==2.31.0\nalpha==2.0\n'

        depends.install_nodes()

        assert depends._moved_base_pins() == ['pyjwt==2.0.0']
        assert (run.env / 'cache' / 'moved.txt').read_text(encoding='utf-8') == 'pyjwt==2.0.0\n'
        (install,) = run.installs
        assert install.lines == ['pyjwt==2.0.0']

    def test_the_moved_closure_is_installed_less_what_is_held_at_that_version_and_less_the_excludes(self, run):
        """Of the moved packages' closure, a pin the engine or the run's folder holds at that version is left
        out, as is an excluded name.
        """
        depends.use_environment(str(run.env))
        self._node(run, 'llm_x')
        self._installed(run.site, 'pyjwt', '2.13.0')
        self._installed(run.site, 'same', '1.0')
        self._installed(run.env / 'site-libs', 'there', '3.0')
        run.fail.add('nodes-under-base')
        run.moved_pins = 'pyjwt==2.0.0\nsame==1.0\nthere==3.0\nopencv-python==4.10.0\n'

        depends.install_nodes()

        (install,) = run.installs
        assert install.lines == ['pyjwt==2.0.0']

    def test_a_nodes_file_installs_the_moved_base_packages_first_then_its_own_closure(self, run):
        """After a joint resolve, a node's depends() reuses the already-compiled moved-base closure
        instead of recompiling moved.txt, then resolves its own file closure into the run's folder
        with the engine's lock released.
        """
        depends.use_environment(str(run.env))
        node_requirements = self._node(run, 'llm_x')
        second_node = self._node(run, 'llm_y', 'beta>=1.0\n')
        self._installed(run.site, 'pyjwt', '2.13.0')
        run.fail.add('nodes-under-base')
        run.file_pins = 'alpha==2.0\n'
        depends.install_nodes()
        self._installed(run.env / 'site-libs', 'pyjwt', '2.0.0')
        compiled = len(run.calls)

        depends.depends(str(node_requirements))
        depends.depends(str(second_node))

        after = run.calls[compiled:]
        assert [call.kind for call in after] == ['file', 'file'], 'moved-base closure must not recompile on depends()'
        assert [call.locked for call in after] == [False, False]
        assert after[0].base_text == self.JOINT_PINS
        assert [install.lines for install in run.installs] == [['pyjwt==2.0.0'], ['alpha==2.0'], ['alpha==2.0']]
        assert run.installs[1].args[run.installs[1].args.index('--target') + 1] == str(run.env / 'site-libs')

    def test_moved_base_recompiles_when_constraints_change(self, run):
        """If the run's constraints file changes after install_nodes(), _install_moved_base() recompiles."""
        depends.use_environment(str(run.env))
        self._node(run, 'llm_x')
        self._installed(run.site, 'pyjwt', '2.13.0')
        self._installed(run.site, 'requests', '2.32.4')
        run.fail.add('nodes-under-base')
        run.base_pins = 'pyjwt==2.13.0\nrequests==2.32.4\n'
        run.joint_pins = 'pyjwt==2.0.0\nrequests==2.32.4\nalpha==2.0\n'
        depends.install_nodes()
        self._installed(run.env / 'site-libs', 'pyjwt', '2.0.0')
        before = len(run.calls)

        # Unchanged constraints -> no recompile
        depends._install_moved_base(depends.target_dir())
        assert len(run.calls) == before

        # Updated constraints moving a second base package -> recompiles moved closure
        (run.env / 'cache' / 'constraints.txt').write_text(
            'pyjwt==2.0.0\nrequests==2.31.0\nalpha==2.0\n', encoding='utf-8'
        )
        run.moved_pins = 'pyjwt==2.0.0\nrequests==2.31.0\n'
        depends._install_moved_base(depends.target_dir())
        assert [c.kind for c in run.calls[before:]] == ['moved']
        assert run.installs[-1].lines == ['requests==2.31.0']

    def test_a_failed_install_is_raised_and_run_again_with_the_network_when_the_run_was_offline(self, run, monkeypatch):
        """A uv failure raises 'Failed to install'; from the wheel cache first, it is run once more with the network."""
        depends.use_environment(str(run.env))
        self._node(run, 'llm_x')
        self._installed(run.site, 'pyjwt', '2.13.0')
        run.fail.add('nodes-under-base')
        modes = []

        class OfflineFails:
            stdout = iter(())

            def __init__(self, args, **kwargs):
                self.returncode = 1 if os.environ.get('UV_OFFLINE') else 0
                modes.append('offline' if self.returncode else 'online')

            def wait(self):
                return self.returncode

        monkeypatch.setattr(depends.subprocess, 'Popen', OfflineFails)
        monkeypatch.setenv('UV_OFFLINE', '1')

        depends.install_nodes()

        assert modes == ['offline', 'online']

        class AlwaysFails(OfflineFails):
            def __init__(self, args, **kwargs):
                self.returncode = 1
                modes.append('failed')

        monkeypatch.setattr(depends.subprocess, 'Popen', AlwaysFails)
        with pytest.raises(RuntimeError, match='Failed to install') as online_failure:
            depends.install_nodes()

        assert modes == ['offline', 'online', 'failed']
        assert depends._FROM_CACHE_ALONE not in str(online_failure.value), 'it was never tried from the cache alone'

        # Offline again and failing both times: the error carries the failure from the wheel cache alone too
        monkeypatch.setenv('UV_OFFLINE', '1')
        with pytest.raises(RuntimeError, match='Failed to install') as both_failed:
            depends.install_nodes()

        assert modes == ['offline', 'online', 'failed', 'failed', 'failed']
        assert f' | {depends._FROM_CACHE_ALONE}Failed to install' in str(both_failed.value)

    def test_the_joint_resolve_starts_from_the_wheel_cache_again_when_the_run_was_offline(self, run, monkeypatch):
        """The compile under the base failed and its retry with the network cleared UV_OFFLINE: it is set
        again before the base files and the nodes' are resolved together.
        """
        depends.use_environment(str(run.env))
        self._node(run, 'llm_x')
        run.fail.add('nodes-under-base')
        monkeypatch.setenv('UV_OFFLINE', '1')
        recorder = depends._compile_constraints

        def going_online_on_failure(
            constraints_path, combined_path, overrides_path, base_path=None, attempt=False, excludes=None
        ):
            try:
                return recorder(constraints_path, combined_path, overrides_path, base_path, excludes=excludes)
            except RuntimeError:
                # What the real compile leaves behind: its second try, with the network, cleared the variable
                os.environ.pop('UV_OFFLINE', None)
                raise

        monkeypatch.setattr(depends, '_compile_constraints', going_online_on_failure)

        depends.install_nodes()

        assert self._kinds(run) == ['base', 'nodes', 'joint', 'nodes']
        assert [call.offline for call in run.calls] == ['1', '1', '1', '1']

    def test_the_joint_resolve_alone_leaves_out_what_the_exclude_hooks_leave_out(self, run, exe_dir):
        """Under a model server torch is never installed, and on Linux its CUDA packages do not resolve from
        an image's wheel cache: the base files' and the nodes' resolve together leaves out what the hooks
        exclude. The base set's and the nodes' own resolves leave out nothing.
        """
        depends.use_environment(str(run.env))
        self._node(run, 'llm_x')
        run.fail.add('nodes-under-base')
        _write(exe_dir / '_depends_hooks.py', 'def excludes(packages): return ["torchvision", "torch"]\n')

        depends.install_nodes()

        assert self._kinds(run) == ['base', 'nodes', 'joint', 'nodes']
        assert [call.excludes for call in run.calls] == [None, None, ['torch', 'torchvision'], None]

    def test_a_hook_that_refuses_the_joint_resolve_is_raised_as_its_refusal(self, run, exe_dir):
        """A hook that refuses even with no package named fails the run with its own words, not as a resolve."""
        depends.use_environment(str(run.env))
        self._node(run, 'llm_x')
        run.fail.add('nodes-under-base')
        _write(
            exe_dir / '_depends_hooks.py',
            'def excludes(packages):\n    raise ValueError("never resolved on a hosted engine")\n',
        )

        with pytest.raises(depends.ExcludeHookRefused, match='never resolved on a hosted engine'):
            depends.install_nodes()

        assert self._kinds(run) == ['base', 'nodes']

    def test_an_exclude_hook_that_refuses_is_not_tried_again_with_the_network(self, run, exe_dir, monkeypatch):
        """A refusal is ExcludeHookRefused, a RuntimeError: one resolve, no second try, and the run stays offline."""
        tool = _write(exe_dir / 'tool' / 'requirements.txt', 'torch\n')
        _write(
            exe_dir / '_depends_hooks.py',
            'def excludes(packages):\n    raise ValueError("never installed on a hosted engine")\n',
        )
        resolves = []
        monkeypatch.setattr(depends, '_install_dry_run', lambda *a: resolves.append(a) or ['torch'])
        monkeypatch.setenv('UV_OFFLINE', '1')

        with pytest.raises(depends.ExcludeHookRefused, match='never installed on a hosted engine') as refused:
            depends._install_requirements(str(tool), str(run.cache / 'constraints.txt'))

        assert isinstance(refused.value, RuntimeError)
        assert len(resolves) == 1
        assert os.environ.get('UV_OFFLINE') == '1'
        assert run.installs == []

    def test_a_file_of_no_node_of_the_run_installs_against_the_base_constraints_not_the_runs(self, run, monkeypatch):
        """The run's constraints came from the joint resolve: an ai file, installed into the shared
        site-packages, is installed against the base constraints, and nothing is compiled for it.
        """
        depends.use_environment(str(run.env))
        self._node(run, 'llm_x')
        run.fail.add('nodes-under-base')
        depends.install_nodes()
        assert (run.env / 'cache' / 'constraints.txt').read_text(encoding='utf-8') == self.JOINT_PINS
        compiled = len(run.calls)
        installs = []
        monkeypatch.setattr(depends, '_install_requirements', lambda *a: installs.append(a))
        monkeypatch.setattr(depends, '_apply_pywin32_hack', lambda: None)

        depends.depends(str(run.ai_requirements))

        assert installs == [(str(run.ai_requirements), str(run.cache / 'base-constraints.txt'))]
        assert len(run.calls) == compiled, 'the base key is current: nothing is compiled'
        # Installs into the shared site-packages read the base set's overrides, never the run's
        assert depends._install_overrides_path() == str(run.cache / 'base-overrides.txt')

        # A base file added since (a model loader's) compiles the base again, and still installs against it
        loader = _write(run.ai_requirements.parent / 'common' / 'models' / 'requirements.txt', 'requests\n')
        depends.depends(str(loader))

        assert installs[1] == (str(loader), str(run.cache / 'base-constraints.txt'))
        assert self._kinds(run)[compiled:] == ['base']

    def test_in_an_environment_a_file_of_no_base_and_no_node_is_the_processs_own(self, run, exe_dir, monkeypatch):
        """Neither a base file nor under a named node folder: resolved with ensure_constraints and installed
        into the run's own folder, never through the shared site-packages install.
        """
        depends.use_environment(str(run.env))
        tool = _write(exe_dir / 'tool' / 'requirements.txt', 'beta\n')
        run.file_pins = 'beta==1.0\n'
        monkeypatch.setattr(depends, '_install_requirements', lambda *a: pytest.fail('not the shared install'))

        depends.depends(str(tool))

        assert self._kinds(run) == ['base', 'nodes', 'file']
        assert 'beta' in run.calls[1].requirements
        assert os.path.basename(run.calls[1].base_path).startswith('base-constraints.')
        assert run.calls[2].base_path == str(run.env / 'cache' / 'constraints.txt')
        assert [call.locked for call in run.calls] == [True, False, False]
        (install,) = run.installs
        assert install.lines == ['beta==1.0'] and install.locked is False
        assert install.args[install.args.index('--target') + 1] == str(run.env / 'site-libs')
        assert (run.env / 'cache' / 'constraints.txt').read_text(encoding='utf-8') == self.BASE_PINS + self.NODES_PINS

    def test_without_an_environment_a_file_that_does_not_resolve_under_the_base_gets_a_private_folder(
        self, run, exe_dir, monkeypatch
    ):
        """The compile under the base fails: the process adopts a temporary folder, first on sys.path, the file
        is resolved again with the base files and installed there; the engine's packages are not installed into.
        """
        import shutil
        import tempfile

        tool = _write(exe_dir / 'tool' / 'requirements.txt', 'beta\n')
        run.fail.add('nodes-under-base')
        run.file_pins = 'beta==2.0\n'
        adopt = depends._adopt_private_environment
        adopted_under_lock = []

        def tracked_adopt():
            adopted_under_lock.append(bool(run.held))
            adopt()

        monkeypatch.setattr(depends, '_adopt_private_environment', tracked_adopt)
        monkeypatch.setattr(tempfile, 'tempdir', str(exe_dir))
        monkeypatch.setattr(sys, 'path', list(sys.path))
        monkeypatch.setattr(depends, '_install_requirements', lambda *a: pytest.fail('not the shared install'))

        try:
            depends.depends(str(tool))

            adopted = depends._env_dir
            assert adopted is not None and os.path.dirname(adopted) == str(exe_dir)
            target = os.path.join(adopted, 'site-libs')
            assert depends.target_dir() == target
            assert sys.path[0] == target and os.path.isdir(target)
            # Under the base (refused, the folder adopted under the lock), then in the folder with the lock
            # released: under the base again, with the base files, the nodes' closure, the file's closure
            assert self._kinds(run) == ['base', 'nodes', 'nodes', 'joint', 'nodes', 'file']
            assert adopted_under_lock == [True]
            assert [call.locked for call in run.calls] == [True, True, False, False, False, False]
            assert 'beta' in run.calls[3].requirements and 'pyjwt' in run.calls[3].requirements
            with open(os.path.join(adopted, 'cache', 'constraints.txt'), encoding='utf-8') as f:
                assert f.read() == self.JOINT_PINS
            (install,) = run.installs
            assert install.lines == ['beta==2.0'] and install.locked is False
            assert str(tool) in depends._processed
            assert install.args[install.args.index('--target') + 1] == target
            assert not (run.cache / 'constraints.txt').exists(), 'the shared constraints are not written'
        finally:
            if depends._env_dir is not None:
                shutil.rmtree(depends._env_dir, ignore_errors=True)

    def test_without_an_environment_a_file_that_resolves_under_the_base_installs_as_before(
        self, run, exe_dir, monkeypatch
    ):
        """Nothing fails: the shared constraints, the shared site-packages install, and no folder is adopted."""
        tool = _write(exe_dir / 'tool' / 'requirements.txt', 'beta\n')
        path_before = list(sys.path)
        installs = []
        monkeypatch.setattr(depends, '_install_requirements', lambda *a: installs.append(a))
        monkeypatch.setattr(depends, '_adopt_private_environment', lambda: pytest.fail('no folder may be adopted'))
        monkeypatch.setattr(depends, '_apply_pywin32_hack', lambda: None)

        depends.depends(str(tool))

        assert installs == [(str(tool), str(run.cache / 'constraints.txt'))]
        assert self._kinds(run) == ['base', 'nodes']
        assert depends._env_dir is None and depends.target_dir() is None
        assert run.installs == [], 'nothing is installed with --target'
        assert sys.path == path_before

    def test_a_file_installed_for_other_processes_fails_where_it_does_not_resolve_and_adopts_nothing(
        self, run, exe_dir, monkeypatch
    ):
        """``shared``: a build step installs a test run's packages. A folder of that step's own is one the
        run never reads, so the failed compile is the step's error, with the resolver's message.
        """
        tool = _write(exe_dir / 'tool' / 'requirements.txt', 'beta\n')
        run.fail.add('nodes-under-base')
        path_before = list(sys.path)
        monkeypatch.setattr(depends, '_adopt_private_environment', lambda: pytest.fail('no folder may be adopted'))
        monkeypatch.setattr(depends, '_install_requirements', lambda *a: pytest.fail('nothing may be installed'))
        monkeypatch.setattr(depends, '_apply_pywin32_hack', lambda: None)

        with pytest.raises(RuntimeError, match="cannot be installed into the engine's packages") as refused:
            depends.depends(str(tool), shared=True)

        assert str(tool) in str(refused.value) and 'Failed to compile constraints' in str(refused.value)
        assert depends._env_dir is None and depends.target_dir() is None
        assert run.installs == [] and str(tool) not in depends._processed
        assert sys.path == path_before

    def test_a_file_installed_for_other_processes_goes_into_the_engines_packages(self, run, exe_dir, monkeypatch):
        """``shared`` and nothing fails: the shared constraints and the shared site-packages install."""
        tool = _write(exe_dir / 'tool' / 'requirements.txt', 'beta\n')
        installs = []
        monkeypatch.setattr(depends, '_install_requirements', lambda *a: installs.append(a))
        monkeypatch.setattr(depends, '_adopt_private_environment', lambda: pytest.fail('no folder may be adopted'))
        monkeypatch.setattr(depends, '_apply_pywin32_hack', lambda: None)

        depends.depends(str(tool), shared=True)

        assert installs == [(str(tool), str(run.cache / 'constraints.txt'))]
        assert depends._env_dir is None and run.installs == []

    def test_a_file_installed_for_other_processes_is_refused_by_a_process_with_a_folder_of_its_own(
        self, run, exe_dir, monkeypatch
    ):
        """``shared`` in a process that named its folder: what it installs goes there, so the call is refused."""
        depends.use_environment(str(run.env))
        tool = _write(exe_dir / 'tool' / 'requirements.txt', 'beta\n')
        monkeypatch.setattr(depends, '_install_requirements', lambda *a: pytest.fail('nothing may be installed'))
        monkeypatch.setattr(depends, '_apply_pywin32_hack', lambda: None)

        with pytest.raises(RuntimeError, match='this process installs into a folder of its own'):
            depends.depends(str(tool), shared=True)

        assert run.installs == [] and str(tool) not in depends._processed

    def test_files_that_change_under_the_compile_start_it_again_and_never_cost_a_private_folder(
        self, run, exe_dir, monkeypatch
    ):
        """A build syncing ai beside the install: the compile is started again, and the file installs as usual."""
        tool = _write(exe_dir / 'tool' / 'requirements.txt', 'beta\n')
        ensure = depends._ensure_constraints
        tries = []

        def unsettled_twice(requirements=None):
            tries.append(requirements)
            if len(tries) <= 2:
                raise depends.InputsUnsettled('Refusing to compile constraints: ai requirements not found')
            return ensure(requirements)

        installs = []
        monkeypatch.setattr(depends, '_ensure_constraints', unsettled_twice)
        monkeypatch.setattr(depends, '_SETTLE_SECONDS', 0)
        monkeypatch.setattr(depends, '_install_requirements', lambda *a: installs.append(a))
        monkeypatch.setattr(depends, '_adopt_private_environment', lambda: pytest.fail('no folder may be adopted'))
        monkeypatch.setattr(depends, '_apply_pywin32_hack', lambda: None)

        depends.depends(str(tool))

        assert len(tries) == 3
        assert installs == [(str(tool), str(run.cache / 'constraints.txt'))]
        assert depends._env_dir is None

    def test_ai_requirements_put_back_while_the_install_waits_are_found_at_the_next_try(
        self, run, exe_dir, monkeypatch
    ):
        """The real refusal, not a stand-in for it: ai's requirements are away (a build syncing ai), the
        compile refuses as ``InputsUnsettled``, and the try after they are back installs as usual.
        """
        tool = _write(exe_dir / 'tool' / 'requirements.txt', 'beta\n')
        ai_requirements = exe_dir / 'ai' / 'requirements.txt'
        kept = ai_requirements.read_text(encoding='utf-8')
        ai_requirements.unlink()
        with pytest.raises(depends.InputsUnsettled, match='Refusing to compile constraints'):
            depends.ensure_constraints(str(tool))

        waits = []

        def put_back(seconds):
            waits.append(seconds)
            ai_requirements.write_text(kept, encoding='utf-8')

        installs = []
        monkeypatch.setattr(depends.time, 'sleep', put_back)
        monkeypatch.setattr(depends, '_install_requirements', lambda *a: installs.append(a))
        monkeypatch.setattr(depends, '_adopt_private_environment', lambda: pytest.fail('no folder may be adopted'))
        monkeypatch.setattr(depends, '_apply_pywin32_hack', lambda: None)

        depends.depends(str(tool))

        assert waits == [depends._SETTLE_SECONDS]
        assert installs == [(str(tool), str(run.cache / 'constraints.txt'))]
        assert depends._env_dir is None

    def test_files_that_never_hold_still_fail_the_install_and_cost_no_private_folder(self, run, exe_dir, monkeypatch):
        """Every try finds the files changed: the caller's error, as it stands, and no folder is adopted."""
        tool = _write(exe_dir / 'tool' / 'requirements.txt', 'beta\n')
        tries = []

        def never_settled(requirements=None):
            tries.append(requirements)
            raise depends.InputsUnsettled('Failed to compile constraints: x went away; start again')

        monkeypatch.setattr(depends, '_ensure_constraints', never_settled)
        monkeypatch.setattr(depends, '_SETTLE_SECONDS', 0)
        monkeypatch.setattr(depends, '_install_requirements', lambda *a: pytest.fail('nothing may be installed'))
        monkeypatch.setattr(depends, '_adopt_private_environment', lambda: pytest.fail('no folder may be adopted'))
        monkeypatch.setattr(depends, '_apply_pywin32_hack', lambda: None)

        with pytest.raises(depends.InputsUnsettled, match='went away'):
            depends.depends(str(tool))

        assert len(tries) == depends._SETTLE_TRIES
        assert depends._env_dir is None and str(tool) not in depends._processed

    def test_a_folder_taken_for_this_process_alone_is_said_on_stderr(self, run, exe_dir, monkeypatch, capsys):
        """Without ``shared`` the folder is taken, and stderr names the file and carries the resolver's message."""
        import shutil
        import tempfile

        tool = _write(exe_dir / 'tool' / 'requirements.txt', 'beta\n')
        run.fail.add('nodes-under-base')
        run.file_pins = 'beta==2.0\n'
        monkeypatch.setattr(tempfile, 'tempdir', str(exe_dir))
        monkeypatch.setattr(sys, 'path', list(sys.path))

        try:
            depends.depends(str(tool))
            said = capsys.readouterr().err
            assert str(tool) in said and 'for this process alone' in said and 'Failed to compile constraints' in said
        finally:
            if depends._env_dir is not None:
                shutil.rmtree(depends._env_dir, ignore_errors=True)

    def test_without_an_environment_depends_with_no_file_raises_and_adopts_nothing(self, run, monkeypatch):
        """No file is being installed: a failed compile is the caller's error, and no folder is adopted."""
        run.fail.add('base')
        monkeypatch.setattr(depends, '_adopt_private_environment', lambda: pytest.fail('no folder may be adopted'))
        monkeypatch.setattr(depends, '_install_requirements', lambda *a: pytest.fail('nothing may be installed'))
        monkeypatch.setattr(depends, '_apply_pywin32_hack', lambda: None)

        with pytest.raises(RuntimeError, match='Failed to compile constraints'):
            depends.depends()

        assert self._kinds(run) == ['base']
        assert depends._env_dir is None
        assert run.installs == []

    def test_install_nodes_holds_the_engines_lock_for_the_base_only(self, run, monkeypatch):
        """The base constraints are compiled under install.lock, the heartbeat already running; the nodes are
        resolved and the moved base packages installed with the lock released.
        """
        depends.use_environment(str(run.env))
        self._node(run, 'llm_x')
        self._installed(run.site, 'pyjwt', '2.13.0')
        run.fail.add('nodes-under-base')
        events = self._track_heartbeat(run, monkeypatch)

        depends.install_nodes()

        # One heartbeat over all of it: started before the lock is taken, stopped after the install, and no
        # step inside starts or stops another
        assert events == [('start', False), ('bootstrap', True), ('stop', 1)]
        assert depends._heartbeat_thread is None
        assert self._kinds(run) == ['base', 'nodes', 'joint', 'nodes', 'moved']
        assert [call.locked for call in run.calls] == [True, False, False, False, False]
        assert [install.locked for install in run.installs] == [False]
        assert run.held == []

    def test_with_a_folder_of_its_own_only_the_base_is_compiled_under_the_engines_lock(self, run):
        """ensure_constraints in a run's folder (the image's warm step): the base set, the shared cache's, is
        compiled under the engine's install.lock; the nodes are resolved in the run's folder with no lock held.
        """
        depends.use_environment(str(run.env))
        self._node(run, 'llm_x')

        depends.ensure_constraints()

        assert self._kinds(run) == ['base', 'nodes']
        assert [call.held for call in run.calls] == [[str(run.cache / 'install.lock')], []]
        assert run.held == []

    def test_a_lock_its_thread_holds_already_is_refused_at_once(self, run):
        """Asked for again by the thread that holds it, install.lock would be waited for forever: it is refused."""
        lock_path = str(run.cache / 'install.lock')

        with depends.FileLock(lock_path):
            with pytest.raises(RuntimeError, match='held by this thread already'):
                depends.ensure_constraints()

        # Released, it is taken as before
        depends.ensure_constraints()
        assert self._kinds(run) == ['base']
        assert run.held == []

    def test_depends_with_no_file_in_a_folder_of_its_own_compiles_under_the_lock_it_holds(self, run):
        """depends() with no file holds install.lock while the run's constraints are brought up to date: the base is
        compiled under that lock, not refused as one this thread asks for again.
        """
        depends.use_environment(str(run.env))
        self._node(run, 'llm_x')

        depends.depends()

        assert self._kinds(run) == ['base', 'nodes']
        assert [call.held for call in run.calls] == [[str(run.cache / 'install.lock')]] * 2
        assert run.held == []

    @pytest.mark.skipif(
        os.name == 'nt',
        reason='on Windows it is tried again for a while: a scanner holding the file fails the open too',
    )
    def test_a_lock_file_that_cannot_be_opened_is_raised_not_waited_for(self, tmp_path, monkeypatch):
        """On Linux and macOS another process's lock never fails the open: one that fails (a folder this process
        cannot write) is raised at once, where it was waited for forever.
        """

        def refused(*args, **kwargs):
            raise PermissionError(13, 'Permission denied')

        monkeypatch.setattr(depends, 'open', refused, raising=False)
        monkeypatch.setattr(depends, 'monitorStatus', lambda message: pytest.fail(f'waited: {message}'))

        with pytest.raises(PermissionError):
            with depends.FileLock(str(tmp_path / 'install.lock')):
                pass

        assert depends._held_locks.paths == set()

    def test_a_lock_call_that_fails_but_for_another_processs_lock_is_raised_not_waited_for(self, tmp_path, monkeypatch):
        """The lock call refuses another process's lock with one error alone (EACCES from msvcrt.locking,
        EWOULDBLOCK from flock): another (a file system without locks) is raised at once, where it was waited
        for forever.
        """

        def no_locks(*args, **kwargs):
            raise OSError(errno.ENOLCK, 'No locks available')

        if os.name == 'nt':
            monkeypatch.setattr(depends.msvcrt, 'locking', no_locks)
        else:
            monkeypatch.setattr(depends.fcntl, 'flock', no_locks)
        monkeypatch.setattr(depends, 'monitorStatus', lambda message: pytest.fail(f'waited: {message}'))

        with pytest.raises(OSError, match='No locks available'):
            with depends.FileLock(str(tmp_path / 'install.lock')):
                pass

        assert depends._held_locks.paths == set()

    @pytest.mark.skipif(os.name != 'nt', reason='Windows: a scanner holding the file fails its open')
    def test_on_windows_a_lock_file_that_cannot_be_opened_is_tried_again_for_a_while_then_raised(
        self, tmp_path, monkeypatch
    ):
        """A file a scanner holds fails the open like one that cannot be written (the same PermissionError):
        an open that fails a moment is tried again and the lock taken; one that keeps failing is raised once
        ``_OPEN_RETRY_SECONDS`` have passed.
        """
        clock = [0.0]
        monkeypatch.setattr(
            depends,
            'time',
            SimpleNamespace(
                monotonic=lambda: clock[0],
                time=lambda: clock[0],
                sleep=lambda seconds: clock.__setitem__(0, clock[0] + seconds),
            ),
        )
        waits = []

        def wait(message):
            # Fails fast where an open that keeps failing is never raised
            if len(waits) > 100:
                pytest.fail('never raised')
            waits.append(message)

        monkeypatch.setattr(depends, 'monitorStatus', wait)
        lock_path = str(tmp_path / 'install.lock')
        real_open = open
        failures = [2]

        def held_by_a_scanner(path, *args, **kwargs):
            if path == lock_path and failures[0]:
                failures[0] -= 1
                raise PermissionError(13, 'Permission denied')
            return real_open(path, *args, **kwargs)

        monkeypatch.setattr(depends, 'open', held_by_a_scanner, raising=False)
        with depends.FileLock(lock_path):
            assert len(waits) == 2

        failures[0] = -1
        waits.clear()
        started = clock[0]
        with pytest.raises(PermissionError):
            with depends.FileLock(lock_path):
                pass

        # Tried once a second for 30 seconds
        assert (len(waits), clock[0] - started) == (30, 30.0)
        assert depends._held_locks.paths == set()

    def test_a_files_own_install_runs_under_one_heartbeat_started_once_the_lock_is_released(self, run, monkeypatch):
        """depends(<own file>) in an environment: one heartbeat over the resolve, the moved base packages and
        the file's closure, stopped after the last install; no step inside starts or stops another.
        """
        depends.use_environment(str(run.env))
        node_requirements = self._node(run, 'llm_x')
        self._installed(run.site, 'pyjwt', '2.13.0')
        run.fail.add('nodes-under-base')
        run.file_pins = 'alpha==2.0\n'
        events = self._track_heartbeat(run, monkeypatch)

        depends.depends(str(node_requirements))

        assert events == [('bootstrap', True), ('start', False), ('stop', 2)]
        assert depends._heartbeat_thread is None
        assert self._kinds(run) == ['base', 'nodes', 'joint', 'nodes', 'moved', 'file']
        assert [install.lines for install in run.installs] == [['pyjwt==2.0.0'], ['alpha==2.0']]

    def test_warm_install_nodes_and_depends_skip_global_install_lock(self, run, tmp_path, monkeypatch):
        """Once tools are bootstrapped and base-constraints.txt is current, a fresh launch's install_nodes(),
        _ensure_constraints(), and own depends() all proceed without acquiring install.lock.
        """
        depends.use_environment(str(run.env))
        node_requirements = self._node(run, 'llm_x')
        # First launch warms base-constraints.txt under install.lock
        depends.install_nodes()
        assert (run.cache / 'base-constraints.txt').exists()
        assert (run.cache / 'base.hash').exists()

        # Fresh second launch environment with no per-run cache: forces _ensure_constraints() to compile
        # nodes-constraints.txt while reading the warm base-constraints.txt without install.lock.
        second_env = tmp_path / 'env2'
        depends.use_environment(str(second_env))
        monkeypatch.setattr(depends, '_is_bootstrapped', lambda: True)

        class _NoLock(depends.FileLock):
            def __enter__(self):
                raise AssertionError(f'install.lock must not be acquired when base is current: {self.lock_path}')

        monkeypatch.setattr(depends, 'FileLock', _NoLock)

        depends.install_nodes()
        assert (second_env / 'cache' / 'nodes-constraints.txt').exists()
        assert (second_env / 'cache' / 'constraints.txt').exists()
        depends.depends(str(node_requirements))

    def test_file_lock_uses_short_backoff_on_contention(self, tmp_path, monkeypatch):
        """Contended FileLock retries with short exponential backoff rather than sleeping a full 1.0s each time."""
        clock = [0.0]
        sleeps = []
        statuses = []
        monkeypatch.setattr(
            depends,
            'time',
            SimpleNamespace(
                monotonic=lambda: clock[0],
                time=lambda: clock[0],
                sleep=lambda s: (sleeps.append(s), clock.__setitem__(0, clock[0] + s)),
            ),
        )
        monkeypatch.setattr(depends, 'monitorStatus', statuses.append)

        attempts = [0]

        def flaky_lock(*args, **kwargs):
            attempts[0] += 1
            if attempts[0] <= 3:
                if os.name == 'nt':
                    raise PermissionError(errno.EACCES, 'locked')
                raise BlockingIOError(errno.EWOULDBLOCK, 'locked')

        if os.name == 'nt':
            monkeypatch.setattr(depends.msvcrt, 'locking', flaky_lock)
        else:
            monkeypatch.setattr(depends.fcntl, 'flock', flaky_lock)

        with depends.FileLock(str(tmp_path / 'install.lock')):
            pass

        assert sleeps == [0.02, 0.04, 0.08]
        # Throttled to poll_interval (1.0s), so only 1 status message across 0.14s of retries
        assert len(statuses) == 1

    def test_zero_install_nodes_skip_redundant_file_closure_compiles(self, run):
        """After install_nodes(), when every pin in nodes-constraints.txt is already satisfied in
        engine site-packages or site-libs, per-node depends() calls skip _install_closure entirely.
        """
        depends.use_environment(str(run.env))
        node_a = self._node(run, 'node_a', 'alpha>=1.0\n')
        node_b = self._node(run, 'node_b', 'beta>=2.0\n')
        node_c = self._node(run, 'node_c', 'gamma>=3.0\n')
        run.nodes_pins = 'alpha==1.0\nbeta==2.0\ngamma==3.0\n'
        self._installed(run.site, 'alpha', '1.0')
        self._installed(run.site, 'beta', '2.0')
        self._installed(run.env / 'site-libs', 'gamma', '3.0')

        depends.install_nodes()
        compiled_after_install_nodes = len(run.calls)

        depends.depends(str(node_a))
        depends.depends(str(node_b))
        depends.depends(str(node_c))

        assert len(run.calls) == compiled_after_install_nodes
        assert 'file' not in self._kinds(run)
        assert run.installs == []
        assert not (run.env / 'cache' / 'file-constraints.txt').exists()

    def test_zero_install_fast_path_still_runs_exclude_hooks_and_does_not_leak_other_nodes(self, run, exe_dir):
        """Skipping file closure compile still invokes exclude hooks with [] when everything is installed,
        and falls back to per-file compile (without passing another node's uninstalled pin to hooks) when
        nodes-constraints.txt still has uninstalled pins.
        """
        depends.use_environment(str(run.env))
        node_a = self._node(run, 'node_a', 'alpha>=1.0\n')
        self._node(run, 'node_b', 'forbidden>=1.0\n')
        run.nodes_pins = 'alpha==1.0\nforbidden==1.0\n'
        run.file_pins = 'alpha==1.0\n'
        self._installed(run.site, 'alpha', '1.0')
        _write(
            exe_dir / '_depends_hooks.py',
            'def excludes(packages):\n'
            '    if "forbidden" in packages:\n'
            '        raise ValueError("forbidden blocked")\n'
            '    return []\n',
        )

        depends.install_nodes()
        # node_b's uninstalled 'forbidden' prevents the whole-scope skip, so node_a compiles its own file
        # closure and hooks only see node_a's missing pins ([]), never node_b's 'forbidden'.
        depends.depends(str(node_a))
        assert self._kinds(run)[-1] == 'file'
        assert run.installs == []

        # Now install forbidden and install an unconditional refusal hook: fast path still raises
        # without spawning a file closure compile.
        self._installed(run.site, 'forbidden', '1.0')
        _write(
            exe_dir / '_depends_hooks.py',
            'def excludes(packages):\n    raise ValueError("always refuse")\n',
        )
        node_c = self._node(run, 'node_c', 'alpha>=1.0\n')
        depends.install_nodes()
        before_calls = len(run.calls)
        with pytest.raises(depends.ExcludeHookRefused, match='always refuse'):
            depends.depends(str(node_c))
        assert len(run.calls) == before_calls

    def test_extra_file_overlapping_uninstalled_base_requirement_rebuilds_nodes_scope_and_installs(self, run, exe_dir):
        """A non-base requirements file whose requirement line already appears in base_files (e.g. an
        optional uninstalled ai/ dependency) must still invalidate nodes-constraints.txt via nodes.hash
        and install into site-libs rather than being skipped by the zero-install fast path.
        """
        depends.use_environment(str(run.env))
        # Base files list an optional package that is NOT installed in engine site-packages
        _write(run.ai_requirements, 'pyjwt\nfaster-whisper\n')
        self._node(run, 'node_a', 'alpha>=1.0\n')
        run.nodes_pins = 'alpha==1.0\n'
        self._installed(run.site, 'alpha', '1.0')

        depends.install_nodes()
        assert (run.env / 'cache' / 'nodes.hash').exists()

        # Now a non-base file asks for faster-whisper (same line as base_files, so requirements.hash
        # of base_files + node_files is unchanged, but node_files's nodes.hash changes).
        extra_req = _write(exe_dir / 'tool' / 'requirements.txt', 'faster-whisper\n')
        run.nodes_pins = 'alpha==1.0\nfaster-whisper==1.1.0\n'
        run.file_pins = 'faster-whisper==1.1.0\n'

        depends.depends(str(extra_req))

        assert [install.lines for install in run.installs] == [['faster-whisper==1.1.0']]
        assert str(extra_req) in depends._processed

    def test_file_closure_does_not_skip_compile_when_a_constraint_include_becomes_a_requirement(self, run, exe_dir):
        """A node file whose ``-c pins.txt`` becomes ``-r pins.txt`` now asks for demo: its old scope is not current."""
        depends.use_environment(str(run.env))
        node_a = self._node(run, 'node_a', 'alpha>=1.0\n-c pins.txt\n')
        _write(node_a.parent / 'pins.txt', 'demo==1.0\n')
        run.nodes_pins = 'alpha==1.0\n'
        self._installed(run.site, 'alpha', '1.0')

        depends.install_nodes()
        assert (run.env / 'cache' / 'nodes.hash').exists()

        node_a.write_text('alpha>=1.0\n-r pins.txt\n', encoding='utf-8')
        assert not depends._node_scope_current(str(node_a))

        run.file_pins = 'demo==1.0\n'
        depends._install_file_closure(str(node_a), str(depends._get_constraints_path()), depends.target_dir())
        assert [install.lines for install in run.installs] == [['demo==1.0']]

    def test_file_closure_does_not_skip_compile_when_a_node_file_has_a_remote_include(self, run, exe_dir):
        """A remote include cannot be fingerprinted locally, so _node_scope_current refuses the skip shortcut."""
        depends.use_environment(str(run.env))
        node_a = self._node(run, 'node_a', 'alpha>=1.0\n-r https://example.com/extra.txt\n')
        run.nodes_pins = 'alpha==1.0\n'
        self._installed(run.site, 'alpha', '1.0')

        depends.install_nodes()
        assert (run.env / 'cache' / 'nodes.hash').exists()

        assert not depends._node_scope_current(str(node_a))

        run.file_pins = 'alpha==1.0\ndemo==1.0\n'
        depends._install_file_closure(str(node_a), str(depends._get_constraints_path()), depends.target_dir())
        assert [install.lines for install in run.installs] == [['demo==1.0']]

    def test_file_closure_tracks_attached_short_includes_and_rewrites_relative_ones(self, run, exe_dir):
        """Attached -r/-c includes are tracked by _node_scope_current and rewritten by _absolute_include."""
        depends.use_environment(str(run.env))
        pins = _write(exe_dir / 'shared' / 'pins.txt', 'alpha>=1.0\n')
        pins_posix = str(pins).replace('\\', '/')
        node_a = self._node(run, 'node_a', f'-r{pins_posix}\n')
        run.nodes_pins = 'alpha==1.0\n'
        self._installed(run.site, 'alpha', '1.0')

        depends.install_nodes()
        assert depends._node_scope_current(str(node_a))

        # Updating the attached include invalidates _node_scope_current so the closure recompiles.
        pins.write_text('alpha>=1.0\ndemo>=1.0\n', encoding='utf-8')
        assert not depends._node_scope_current(str(node_a))

        run.file_pins = 'alpha==1.0\ndemo==1.0\n'
        depends._install_file_closure(str(node_a), str(depends._get_constraints_path()), depends.target_dir())
        assert [install.lines for install in run.installs] == [['demo==1.0']]

        # Relative attached short forms rewrite cleanly; long-form prefixes without '=' or space are untouched.
        rewritten = depends._absolute_include('-rpins.txt', str(exe_dir / 'shared'))
        assert rewritten == f'-r{pins_posix}'
        assert depends._INCLUDE_DIRECTIVE.match('--requirement-extra pins.txt') is None
        assert depends._INCLUDE_LINE.match('--requirement-extra pins.txt') is None

    @pytest.mark.skipif(
        sys.platform == 'win32' or (hasattr(os, 'geteuid') and os.geteuid() == 0),
        reason='needs POSIX file permissions, not root',
    )
    def test_file_closure_does_not_skip_compile_when_a_local_include_is_unreadable(self, run, exe_dir):
        """An unreadable local include hashes as empty, so _node_scope_current refuses the skip shortcut."""
        depends.use_environment(str(run.env))
        node_a = self._node(run, 'node_a', 'alpha>=1.0\n-r extra.txt\n')
        extra = node_a.parent / 'extra.txt'
        extra.write_text('')
        run.nodes_pins = 'alpha==1.0\n'
        self._installed(run.site, 'alpha', '1.0')

        depends.install_nodes()
        assert depends._node_scope_current(str(node_a))

        # The include gains a dependency and can no longer be read: its contents are unknown, not empty
        extra.write_text('demo>=1.0\n')
        extra.chmod(0)
        try:
            assert not depends._node_scope_current(str(node_a))
        finally:
            extra.chmod(0o644)

    def test_file_closure_does_not_skip_compile_when_nodes_hash_is_missing_or_stale(self, run, exe_dir):
        """_install_file_closure requires a matching nodes.hash before skipping the file compile."""
        depends.use_environment(str(run.env))
        node_a = self._node(run, 'node_a', 'alpha>=1.0\n')
        run.nodes_pins = 'alpha==1.0\n'
        self._installed(run.site, 'alpha', '1.0')

        depends.install_nodes()
        nodes_hash_path = run.env / 'cache' / 'nodes.hash'
        assert nodes_hash_path.exists()

        # Simulate _ensure_constraints detecting mid-compile input change (no nodes.hash saved)
        # while the old scope still only lists alpha (already installed) and the file now needs beta.
        node_b = _write(exe_dir / 'tool' / 'requirements.txt', 'beta>=1.0\n')
        nodes_hash_path.unlink()
        run.file_pins = 'beta==2.0\n'
        depends._install_file_closure(str(node_b), str(depends._get_constraints_path()), depends.target_dir())
        assert [install.lines for install in run.installs] == [['beta==2.0']]

        # Stale nodes.hash (mismatching current inputs) also refuses the shortcut
        run.installs.clear()
        nodes_hash_path.write_text('stale-hash', encoding='utf-8')
        depends._install_file_closure(str(node_b), str(depends._get_constraints_path()), depends.target_dir())
        assert [install.lines for install in run.installs] == [['beta==2.0']]

        # Matching nodes.hash with all scope pins installed still takes the fast path
        run.installs.clear()
        depends._processed.clear()
        depends.install_nodes()
        before_calls = len(run.calls)
        depends._install_file_closure(str(node_a), str(depends._get_constraints_path()), depends.target_dir())
        assert len(run.calls) == before_calls
        assert run.installs == []

    def test_file_closure_compile_tries_offline_cache_first_and_falls_back_online(self, exe_dir, monkeypatch):
        """_compile_constraints tries --offline first for file-combined.txt closures (succeeding in 1 call
        on cache hit, falling back online on miss), while non-closure compiles do not pass --offline.
        """
        cache = exe_dir / 'cache'
        combined = _write(cache / 'file-combined.txt', 'alpha\n')
        overrides = _write(cache / 'overrides.txt', '')
        base = _write(cache / 'constraints.txt', 'alpha==1.0\n')
        out = cache / 'file-constraints.txt'
        monkeypatch.delenv('UV_OFFLINE', raising=False)
        monkeypatch.setattr(depends, '_uv_available', lambda: True)

        seen_args = []
        offline_succeeds = [False]

        def fake_run(args, **kwargs):
            seen_args.append(list(args))
            if '--offline' in args and not offline_succeeds[0]:
                return SimpleNamespace(returncode=1, stdout='', stderr='not cached')
            with open(args[args.index('--output-file') + 1], 'w', encoding='utf-8') as f:
                f.write('alpha==1.0\n')
            return SimpleNamespace(returncode=0, stdout='', stderr='')

        monkeypatch.setattr(depends.subprocess, 'run', fake_run)

        # (1) Cache miss: tries --offline first, then falls back online
        depends._compile_constraints(str(out), str(combined), str(overrides), str(base))
        assert len(seen_args) == 2
        assert '--offline' in seen_args[0]
        assert '--offline' not in seen_args[1]
        assert out.read_text(encoding='utf-8') == 'alpha==1.0\n'
        assert 'UV_OFFLINE' not in os.environ

        # (2) Cache hit: succeeds in a single --offline call
        seen_args.clear()
        offline_succeeds[0] = True
        depends._compile_constraints(str(out), str(combined), str(overrides), str(base))
        assert len(seen_args) == 1
        assert '--offline' in seen_args[0]

        # (3) Non-closure compile (e.g. nodes combined): does not pass --offline
        seen_args.clear()
        nodes_combined = _write(cache / 'combined.txt.nodes', 'alpha\n')
        depends._compile_constraints(str(out), str(nodes_combined), str(overrides), str(base))
        assert len(seen_args) == 1
        assert '--offline' not in seen_args[0]

        # (4) Existing constraints file is seeded into the stage before uv runs so uv keeps pin preferences
        seeded_contents = []

        def inspect_stage(args, **kwargs):
            stage_file = args[args.index('--output-file') + 1]
            seeded_contents.append(os.path.isfile(stage_file) and open(stage_file, encoding='utf-8').read())
            with open(stage_file, 'w', encoding='utf-8') as f:
                f.write('alpha==1.0\n')
            return SimpleNamespace(returncode=0, stdout='', stderr='')

        monkeypatch.setattr(depends.subprocess, 'run', inspect_stage)
        out.write_text('alpha==1.0\n', encoding='utf-8')
        depends._compile_constraints(str(out), str(nodes_combined), str(overrides), None)
        assert seeded_contents == ['alpha==1.0\n']

    @staticmethod
    def _track_heartbeat(run, monkeypatch):
        """Replace the heartbeat with one that is seen running, as the real one is, and record its events.

        A start sets ``depends._heartbeat_thread`` and a stop clears it, so a step that owns a heartbeat only
        when none runs behaves as it does for real. Returns the events: ('start', lock held),
        ('bootstrap', lock held), ('stop', installs done by then).
        """
        events = []

        def start():
            events.append(('start', bool(run.held)))
            depends._heartbeat_thread = object()

        def stop():
            events.append(('stop', len(run.installs)))
            depends._heartbeat_thread = None

        monkeypatch.setattr(depends, '_heartbeat_thread', None)
        monkeypatch.setattr(depends, '_start_heartbeat', start)
        monkeypatch.setattr(depends, '_stop_heartbeat', stop)
        monkeypatch.setattr(depends, 'bootstrap', lambda: events.append(('bootstrap', bool(run.held))))
        return events


def test_combine_requirements_strips_leading_utf8_bom(tmp_path):
    """A leading UTF-8 BOM in a requirements file is stripped so uv never sees mid-file U+FEFF."""
    req = tmp_path / 'requirements.txt'
    req.write_bytes(b'\xef\xbb\xbf# comment\nrequests==2.32.0\n')
    out = tmp_path / 'combined.txt'

    depends._combine_requirements([str(req)], str(out))

    text = out.read_text(encoding='utf-8')
    assert '\ufeff' not in text
    assert '# comment\nrequests==2.32.0\n' in text
    assert depends._file_lines(str(req)) == ['requests==2.32.0']
