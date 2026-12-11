"""Unit tests for rocketlib depends.py — the runtime dependency installer.

These exercise the pure, filesystem-level logic (requirement discovery, the
constraints cache key, the combined-requirements file, uv argument building)
without uv, pip, or a network. Every test redirects the "engine executable
directory" into ``tmp_path`` so nothing touches a real engine cache.
"""

import glob
import os
import sys
from types import SimpleNamespace

import pytest

import depends


@pytest.fixture(autouse=True)
def _never_move_the_real_engine(monkeypatch):
    """
    No test moves the packages of the engine running it: this process counts as already moved.

    The move to the lock acts on the interpreter's own site-packages, and it
    installs for real. Only a test with the ``site`` fixture (a fake
    site-packages of its own) re-enables it.
    """
    monkeypatch.setattr(depends, '_converged', True)


@pytest.fixture
def exe_dir(tmp_path, monkeypatch):
    """Point depends at a throwaway engine directory and return it.

    Laid out as a deployed server: no `ai` is found by import, so ai's files are
    the ones under the engine's own ai/ folder, and rocketlib sits under lib/.
    Without this the real `ai` and rocketlib on the test's sys.path would be read.
    """
    monkeypatch.setattr(depends, '_get_executable_dir', lambda: str(tmp_path))
    monkeypatch.setattr(depends, '_imported_ai_root', lambda: None, raising=False)
    monkeypatch.setattr(depends, '_get_lib_dir', lambda: str(tmp_path / 'lib'), raising=False)
    return tmp_path


def _write(path, text='x\n'):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')
    return path


class TestFindRequirementFiles:
    def test_matches_root_nodes_and_ai_globs_only(self, exe_dir):
        _write(exe_dir / 'requirements.txt')
        _write(exe_dir / 'nodes' / 'a' / 'requirements.txt')
        _write(exe_dir / 'nodes' / 'a' / 'requirements_gpu.txt')
        _write(exe_dir / 'ai' / 'x' / 'y' / 'requirements.txt')
        _write(exe_dir / 'lib' / 'rocketlib' / 'requirements.txt')
        _write(exe_dir / 'other' / 'requirements.txt')  # outside every glob
        _write(exe_dir / 'nodes' / 'a' / 'notes.txt')  # wrong name

        found = {os.path.relpath(f, exe_dir) for f in depends._find_requirement_files()}

        assert found == {
            'requirements.txt',
            os.path.join('nodes', 'a', 'requirements.txt'),
            os.path.join('nodes', 'a', 'requirements_gpu.txt'),
            os.path.join('ai', 'x', 'y', 'requirements.txt'),
            os.path.join('lib', 'rocketlib', 'requirements.txt'),
        }

    def test_returns_absolute_paths_without_duplicates(self, exe_dir):
        _write(exe_dir / 'nodes' / 'requirements.txt')

        found = depends._find_requirement_files()

        assert all(os.path.isabs(f) for f in found)
        assert len(found) == len(set(found))

    def test_empty_when_nothing_matches(self, exe_dir):
        assert depends._find_requirement_files() == []

    def test_a_node_unpacked_at_run_time_leaves_the_lock_hash_as_it_was(self, exe_dir):
        _write(exe_dir / 'nodes' / 'node-requirements' / 'llm_x' / 'requirements.txt')
        _write(exe_dir / 'nodes' / 'node-requirements' / 'llm_x' / 'overrides.txt')
        shipped = depends._find_requirement_files() + depends._find_override_files()
        assert sorted(os.path.relpath(f, exe_dir) for f in shipped) == [
            os.path.join('nodes', 'node-requirements', 'llm_x', 'overrides.txt'),
            os.path.join('nodes', 'node-requirements', 'llm_x', 'requirements.txt'),
        ]
        before = depends._compute_hash(depends._find_requirement_files(), depends._find_override_files())

        _write(exe_dir / 'nodes' / 'llm_x' / '.rrnode.sha256', 'abc')
        _write(exe_dir / 'nodes' / 'llm_x' / 'requirements.txt')
        _write(exe_dir / 'nodes' / 'llm_x' / 'overrides.txt')
        _write(exe_dir / 'nodes' / 'llm_x' / 'sub' / 'requirements_gpu.txt')

        assert depends._compute_hash(depends._find_requirement_files(), depends._find_override_files()) == before


class TestComputeHash:
    """The constraints cache key: what the files ask for, never where they are or when they were touched."""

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
        """Replace the uv compile with a recorder that writes a fake constraints file."""
        calls = []

        def fake_compile(constraints_path, *inputs):
            calls.append(constraints_path)
            with open(constraints_path, 'w', encoding='utf-8') as f:
                f.write('pyjwt==2.13.0\n')

        monkeypatch.setattr(depends, '_compile_constraints', fake_compile)
        monkeypatch.setattr(depends, 'updateProgress', lambda message: None)
        return calls

    def test_no_requirement_files_means_no_compile(self, exe_dir, compile_calls):
        path = depends.ensure_constraints()

        assert path == str(exe_dir / 'cache' / 'constraints.txt')
        assert compile_calls == []

    def test_compiles_once_then_reuses_cache(self, exe_dir, compile_calls):
        _write(exe_dir / 'ai' / 'requirements.txt', 'pyjwt\n')

        first = depends.ensure_constraints()
        second = depends.ensure_constraints()

        assert first == second == str(exe_dir / 'cache' / 'constraints.txt')
        assert len(compile_calls) == 1
        assert (exe_dir / 'cache' / 'combined.txt').read_text(encoding='utf-8').endswith('pyjwt\n\n')

    def test_recompiles_when_a_requirement_file_changes(self, exe_dir, compile_calls):
        req = _write(exe_dir / 'ai' / 'requirements.txt', 'pyjwt\n')
        depends.ensure_constraints()

        req.write_text('pyjwt\nrequests\n', encoding='utf-8')
        depends.ensure_constraints()

        assert len(compile_calls) == 2

    def test_recompiles_when_constraints_file_was_deleted(self, exe_dir, compile_calls):
        _write(exe_dir / 'ai' / 'requirements.txt', 'pyjwt\n')
        constraints = depends.ensure_constraints()

        os.remove(constraints)
        depends.ensure_constraints()

        assert len(compile_calls) == 2

    def test_ai_imported_from_a_source_tree_compiles_with_its_own_files_and_the_installed_one(
        self, exe_dir, tmp_path_factory, monkeypatch
    ):
        """R309: dist/server/ai is absent while `ai` is imported from packages/ai/src.

        The compile must read the imported ai's requirements and overrides (mcp>=2
        over crewai's cap) and the file being installed, not a nodes-only set.
        Driven through depends(), the entry point every install goes through.
        """
        _write(exe_dir / 'nodes' / 'agent_crewai' / 'requirements.txt', 'crewai\n')
        source_ai = tmp_path_factory.mktemp('packages') / 'ai' / 'src' / 'ai'
        ai_requirements = _write(source_ai / 'requirements.txt', 'mcp>=2.0.0,<3\n')
        _write(source_ai / 'overrides.txt', 'mcp>=2.0.0,<3\n')
        installed = _write(tmp_path_factory.mktemp('harness') / 'requirements.txt', 'pytest\n')
        monkeypatch.setattr(depends, '_imported_ai_root', lambda: str(source_ai), raising=False)

        # The compile's inputs, read while it runs: before a successful compile
        # they need not be at the cached paths yet
        compiled = []

        def fake_compile(constraints_path, combined_path=None, overrides_path=None):
            with open(combined_path or depends._get_combined_path(), encoding='utf-8') as f:
                combined = f.read()
            with open(overrides_path or depends._get_overrides_path(), encoding='utf-8') as f:
                overrides = f.read()
            compiled.append((combined, overrides))
            with open(constraints_path, 'w', encoding='utf-8') as f:
                f.write('mcp==2.1.0\n')

        monkeypatch.setattr(depends, '_compile_constraints', fake_compile)
        monkeypatch.setattr(depends, 'updateProgress', lambda message: None)
        monkeypatch.setattr(depends, 'bootstrap', lambda: None)
        monkeypatch.setattr(depends, '_install_requirements', lambda *a: None)
        monkeypatch.setattr(depends, '_apply_pywin32_hack', lambda: None)
        monkeypatch.setattr(depends, '_processed', set())

        depends.depends(str(installed))

        assert len(compiled) == 1
        combined, overrides = compiled[0]
        assert f'# Source: {ai_requirements}\n' in combined
        assert f'# Source: {installed}\n' in combined
        assert 'crewai' in combined
        assert 'mcp>=2.0.0,<3' in overrides
        cached = (exe_dir / 'cache' / 'overrides-combined.txt').read_text(encoding='utf-8')
        assert 'mcp>=2.0.0,<3' in cached

    def test_a_set_without_ai_requirements_is_refused_with_nothing_written(self, exe_dir, compile_calls, monkeypatch):
        """No `ai` is reachable and the engine's ai/ is absent: a nodes-only set is never compiled."""
        monkeypatch.setattr(depends, 'error', lambda message: None)
        _write(exe_dir / 'nodes' / 'agent_crewai' / 'requirements.txt', 'crewai\n')

        with pytest.raises(RuntimeError, match='ai requirements'):
            depends.ensure_constraints()

        assert compile_calls == []
        assert os.listdir(exe_dir / 'cache') == []

    def test_a_failed_compile_leaves_the_previous_combined_and_overrides_files(self, exe_dir, monkeypatch):
        """Installs read the cached overrides; they must stay beside the constraints they were compiled with."""
        monkeypatch.setattr(depends, 'updateProgress', lambda message: None)
        _write(exe_dir / 'ai' / 'requirements.txt', 'mcp>=2.0.0,<3\n')
        ai_overrides = _write(exe_dir / 'ai' / 'overrides.txt', 'mcp>=2.0.0,<3\n')

        def compile_succeeds(constraints_path, *inputs):
            with open(constraints_path, 'w', encoding='utf-8') as f:
                f.write('mcp==2.1.0\n')

        monkeypatch.setattr(depends, '_compile_constraints', compile_succeeds)
        depends.ensure_constraints()
        cache = exe_dir / 'cache'
        previous = {name: (cache / name).read_text(encoding='utf-8') for name in sorted(os.listdir(cache))}
        assert {'combined.txt', 'overrides-combined.txt', 'constraints.txt'} <= set(previous)

        # A change whose compile fails: the override goes and crewai's cap comes in
        ai_overrides.unlink()
        _write(exe_dir / 'nodes' / 'agent_crewai' / 'requirements.txt', 'crewai\n')

        def compile_fails(*args):
            raise RuntimeError('Failed to compile constraints')

        monkeypatch.setattr(depends, '_compile_constraints', compile_fails)
        with pytest.raises(RuntimeError, match='Failed to compile constraints'):
            depends.ensure_constraints()

        after = {name: (cache / name).read_text(encoding='utf-8') for name in sorted(os.listdir(cache))}
        assert after == previous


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
        _write(exe_dir / 'nodes' / 'demo' / '_depends_hooks.py', 'def excludes(packages): pass\n')
        _write(exe_dir / 'ai' / 'common' / 'torch' / '_depends_hooks.py', 'def excludes(packages): pass\n')
        _write(exe_dir / 'ai' / 'common' / 'torch' / 'requirements.txt')  # not a hook: wrong name, ignored

        found = {os.path.relpath(f, exe_dir) for f in depends._find_hook_files()}

        assert found == {
            '_depends_hooks.py',
            os.path.join('nodes', 'demo', '_depends_hooks.py'),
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
        _write(plan.req.parents[1] / '_depends_hooks.py', 'def excludes(packages): return ["torch"]\n')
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
        """Covered or resolved within the lock, every package install goes through this command: copied, never linked."""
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


class TestDepends:
    def test_missing_requirements_file_returns_before_bootstrapping(self, tmp_path, monkeypatch):
        monkeypatch.setattr(depends, 'bootstrap', lambda: pytest.fail('bootstrap must not run'))
        monkeypatch.setattr(depends, 'ensure_constraints', lambda: pytest.fail('constraints must not run'))

        depends.depends(str(tmp_path / 'does-not-exist.txt'))


# =============================================================================
# The shipped constraints lock
# =============================================================================

#: The ai package of this source tree, whose message sanitizer the resolver tail uses
_TREE_AI = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..', '..', 'ai', 'src', 'ai'))


def _lock(exe_dir, requirements, overrides=(), python=None, body='pyjwt==2.13.0\n', bootstrap=None):
    """Write a lock beside depends (the fixture's lib dir) recording these lines."""
    header = [
        '# rocketride-constraints-lock: 1',
        f'# python: {python or depends._python_minor()}',
        '# uv: 0.11.25',
        *[f'# requirement: {line}' for line in requirements],
        *[f'# override: {line}' for line in overrides],
        *[f'# bootstrap: {pin}' for pin in (depends._bootstrap_pins() if bootstrap is None else bootstrap)],
    ]
    body_text = '--index-url https://pypi.org/simple\n' + body
    header.append(f'# body-sha256: {depends._lock_body_digest(body_text.splitlines())}')
    return _write(exe_dir / 'lib' / 'constraints.lock', '\n'.join(header) + '\n' + body_text)


@pytest.fixture
def site(tmp_path, monkeypatch):
    """An empty site-packages of the test's own, with this process not yet converged."""
    path = tmp_path / 'site-packages'
    path.mkdir()
    monkeypatch.setattr(depends, '_get_site_packages', lambda: str(path))
    monkeypatch.setattr(depends, '_converged', False)
    return path


def _installed(site, name, version, top_level=None):
    """A dist-info for ``name`` ``version`` in the fake site-packages."""
    info = site / f'{name}-{version}.dist-info'
    info.mkdir()
    (info / 'top_level.txt').write_text((top_level or name) + '\n', encoding='utf-8')
    return info


@pytest.fixture
def no_index(monkeypatch):
    """Fail the test on any full compile or any uv run: what a covered install must never do."""

    def refuse_compile(*args, **kwargs):
        raise AssertionError('a full compile ran')

    def refuse_run(*args, **kwargs):
        raise AssertionError(f'uv ran: {args}')

    monkeypatch.setattr(depends, '_compile_constraints', refuse_compile)
    monkeypatch.setattr(depends.subprocess, 'run', refuse_run)
    monkeypatch.setattr(depends, 'updateProgress', lambda message: None)


@pytest.fixture
def uv_runs(monkeypatch):
    """Record uv runs; each writes the --output-file it is given (the reply set on the list's ``reply``)."""

    class Runs(list):
        pass

    runs = Runs()
    runs.reply = SimpleNamespace(returncode=0, stdout='', stderr='', output='httpx==0.28.1\n--index-url https://x\n')
    # What each compile was asked to resolve: its input file, read before depends removes it
    runs.inputs = []

    def fake_run(args, cwd=None, **kwargs):
        runs.append(list(args))
        if args[1:3] == ['pip', 'compile']:
            with open(os.path.join(cwd, args[3]), encoding='utf-8') as f:
                runs.inputs.append(f.read())
        reply = runs.reply
        if reply.returncode == 0 and '--output-file' in args:
            out = os.path.join(cwd, args[args.index('--output-file') + 1])
            with open(out, 'w', encoding='utf-8') as f:
                f.write(reply.output)
        return SimpleNamespace(returncode=reply.returncode, stdout=reply.stdout, stderr=reply.stderr)

    monkeypatch.setattr(depends.subprocess, 'run', fake_run)
    monkeypatch.setattr(depends, '_uv_available', lambda: True)
    monkeypatch.setattr(depends, '_uv_abs_path', lambda: 'uv')
    # The uv this engine has is the pinned one, unless a test says otherwise
    monkeypatch.setattr(depends, '_uv_version', lambda: depends._BOOTSTRAP_TOOL_VERSIONS['uv'])
    monkeypatch.setattr(depends, 'updateProgress', lambda message: None)
    monkeypatch.setattr(
        depends, '_compile_constraints', lambda *a, **k: (_ for _ in ()).throw(AssertionError('full compile'))
    )
    return runs


@pytest.fixture
def warnings_said(monkeypatch):
    """Record the warnings depends says, with the once-per-process flag reset."""
    said = []
    monkeypatch.setattr(depends, 'warning', lambda message: said.append(message))
    monkeypatch.setattr(depends, '_lock_warning_said', False)
    return said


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


@pytest.mark.usefixtures('site')
class TestShippedLock:
    def test_a_covered_file_installs_against_the_lock_and_resolves_nothing(self, exe_dir, no_index):
        _write(exe_dir / 'ai' / 'requirements.txt', 'pyjwt\n')
        node = _write(exe_dir / 'nodes' / 'x' / 'requirements.txt', 'PyJWT  # auth\n')
        lock = _lock(exe_dir, ['pyjwt'])

        path = depends.ensure_constraints(str(node))

        assert path == str(exe_dir / 'cache' / 'constraints.txt')
        assert open(path, encoding='utf-8').read() == lock.read_text(encoding='utf-8')

    def test_a_comment_only_tree_file_joining_stays_covered(self, exe_dir, no_index, tmp_path_factory):
        """The red this replaces: a tree node's file of comments changed the set and recompiled everything."""
        _write(exe_dir / 'ai' / 'requirements.txt', 'pyjwt\n')
        _lock(exe_dir, ['pyjwt'])
        tree_node = _write(tmp_path_factory.mktemp('tree') / 'scan_cropper' / 'requirements.txt', '# comments only\n')

        assert depends.ensure_constraints(str(tree_node)) == str(exe_dir / 'cache' / 'constraints.txt')

    def test_a_line_the_lock_lacks_is_resolved_alone_within_it_once(self, exe_dir, uv_runs):
        _write(exe_dir / 'ai' / 'requirements.txt', 'pyjwt\n')
        _lock(exe_dir, ['pyjwt'])
        store_node = _write(exe_dir / 'store' / 'requirements.txt', 'pyjwt\nhttpx >= 0.27\n')

        first = depends.ensure_constraints(str(store_node))
        second = depends.ensure_constraints(str(store_node))

        assert first == second and os.path.basename(first).startswith('constraints-')
        assert len(uv_runs) == 1
        args = uv_runs[0]
        assert args[1:3] == ['pip', 'compile'] and '-c' in args
        # Only the line the lock lacks is resolved; the covered pyjwt is the lock's
        assert uv_runs.inputs == ['httpx>=0.27\n']
        assert os.path.normpath(os.path.join(str(exe_dir), args[args.index('-c') + 1])) == str(
            exe_dir / 'cache' / 'constraints.txt'
        )
        text = open(first, encoding='utf-8').read()
        assert text.startswith('# rocketride-constraints-lock: 1') and 'pyjwt==2.13.0' in text
        assert 'httpx==0.28.1' in text and '--index-url https://x' not in text

    def test_a_conflict_fails_that_file_naming_its_lines_and_shows_no_credential(self, exe_dir, uv_runs, monkeypatch):
        monkeypatch.setattr(depends, '_imported_ai_root', lambda: _TREE_AI, raising=False)
        logged = []
        monkeypatch.setattr(depends, 'error', lambda message: logged.append(message))
        _write(exe_dir / 'nodes' / 'x' / 'requirements.txt', 'pyjwt\n')
        lock_lines = sorted(depends._set_lines(depends._find_requirement_files()))
        override_lines = sorted(depends._set_lines(depends._find_override_files()))
        _lock(exe_dir, lock_lines + ['pyjwt'], overrides=override_lines)
        # A private index line the lock lacks, with its credential in the URL: resolved as written, shown redacted
        store_node = _write(
            exe_dir / 'store' / 'requirements.txt',
            'pyjwt==1.0\n--extra-index-url https://builder:LINESENTINEL@private.example.com/simple\n',
        )
        uv_runs.reply = SimpleNamespace(
            returncode=1,
            stdout='',
            stderr=(
                'Resolving with https://builder:s3cretSENTINEL@index.example.com/simple\n'
                'because pyjwt==2.13.0 is pinned and you require pyjwt==1.0, we can conclude your requirements are unsatisfiable\n'
                'api_key=SENTINELSENTINEL\n'
            ),
            output='',
        )

        with pytest.raises(RuntimeError) as refused:
            depends.ensure_constraints(str(store_node))

        message = str(refused.value)
        assert 'pyjwt==1.0' in message and 'does not hold' in message
        assert '--extra-index-url https://***@private.example.com/simple' in message
        assert 'SENTINEL' not in message and 's3cret' not in message
        assert len(message) < 1200
        # The job log (engLib.error) gets the same sanitized text, never the resolver's raw output or the line's credential
        assert len(logged) == 1 and 'pyjwt' in logged[0]
        assert 'SENTINEL' not in logged[0] and 's3cret' not in logged[0]
        # The resolve itself ran on the line as written
        assert 'LINESENTINEL' in uv_runs.inputs[0]

    def test_the_cached_resolve_is_keyed_by_the_lock_text_it_was_built_from(self, exe_dir, uv_runs):
        """The lock file changing between the read and the key cannot pair the new lock's key with the old pins."""
        lock_file = _lock(exe_dir, ['pyjwt'])
        store_node = _write(exe_dir / 'store' / 'requirements.txt', 'httpx>=0.27\n')
        # ensure_constraints makes the cache folder before it calls this
        (exe_dir / 'cache').mkdir(exist_ok=True)
        old = depends.ConstraintsLock(str(lock_file), '3.12', '0.11.25', {'pyjwt'}, set(), 'pyjwt==2.12.0\n')
        new = depends.ConstraintsLock(str(lock_file), '3.12', '0.11.25', {'pyjwt'}, set(), 'pyjwt==2.13.0\n')

        from_old = depends._constraints_for_uncovered(old, str(store_node), ['httpx>=0.27'], str(lock_file))
        from_new = depends._constraints_for_uncovered(new, str(store_node), ['httpx>=0.27'], str(lock_file))

        assert from_old != from_new and len(uv_runs) == 2
        assert 'pyjwt==2.12.0' in open(from_old, encoding='utf-8').read()
        assert 'pyjwt==2.13.0' in open(from_new, encoding='utf-8').read()

    def test_the_resolver_output_is_withheld_when_the_sanitizer_cannot_load(self, exe_dir):
        assert (
            depends._resolver_tail('https://u:SENTINEL@x/simple\nfailed')
            == "the resolver's output is withheld here; it is in the server's debug trace"
        )

    def test_no_lock_resolves_the_whole_set_and_says_so_once(self, exe_dir, monkeypatch, warnings_said):
        compiled = []
        monkeypatch.setattr(
            depends, '_compile_constraints', lambda path, *a: (compiled.append(path), open(path, 'w').close())
        )
        monkeypatch.setattr(depends, 'updateProgress', lambda message: None)
        _write(exe_dir / 'ai' / 'requirements.txt', 'pyjwt\n')

        depends.ensure_constraints()
        depends.ensure_constraints()

        assert len(compiled) == 1
        assert len(warnings_said) == 1 and warnings_said[0].startswith('No constraints lock ships with this engine')

    def test_a_lock_for_another_python_resolves_the_whole_set_and_says_which(self, exe_dir, monkeypatch, warnings_said):
        compiled = []
        monkeypatch.setattr(
            depends, '_compile_constraints', lambda path, *a: (compiled.append(path), open(path, 'w').close())
        )
        monkeypatch.setattr(depends, 'updateProgress', lambda message: None)
        _write(exe_dir / 'ai' / 'requirements.txt', 'pyjwt\n')
        _lock(exe_dir, ['pyjwt'], python='2.7')

        depends.ensure_constraints()

        assert len(compiled) == 1
        assert 'resolved for Python 2.7' in warnings_said[0] and depends._python_minor() in warnings_said[0]

    def test_an_override_the_lock_was_not_resolved_with_resolves_the_whole_set(
        self, exe_dir, monkeypatch, warnings_said
    ):
        compiled = []
        monkeypatch.setattr(
            depends, '_compile_constraints', lambda path, *a: (compiled.append(path), open(path, 'w').close())
        )
        monkeypatch.setattr(depends, 'updateProgress', lambda message: None)
        _write(exe_dir / 'ai' / 'requirements.txt', 'pyjwt\n')
        _write(exe_dir / 'ai' / 'overrides.txt', 'mcp>=2\n')
        _lock(exe_dir, ['pyjwt'])

        depends.ensure_constraints()

        assert len(compiled) == 1 and 'override lines [mcp>=2]' in warnings_said[0]


@pytest.mark.usefixtures('site')
class TestCheckAndRefreshLock:
    def test_check_passes_when_every_line_is_recorded_and_resolves_nothing(self, exe_dir, no_index, capsys):
        _write(exe_dir / 'ai' / 'requirements.txt', 'pyjwt\n')
        _write(exe_dir / 'ai' / 'overrides.txt', 'mcp>=2\n')
        lock = _lock(exe_dir, ['pyjwt'], overrides=['mcp>=2'])

        assert depends.check_lock(str(lock)) == 0
        assert 'covers all 1 requirement lines and 1 override lines' in capsys.readouterr().out

    def test_check_fails_naming_each_line_and_its_file(self, exe_dir, no_index, capsys):
        _write(exe_dir / 'ai' / 'requirements.txt', 'pyjwt\n')
        node = _write(exe_dir / 'nodes' / 'x' / 'requirements.txt', 'httpx>=0.27\n')
        lock = _lock(exe_dir, ['pyjwt', 'gone==1'])

        assert depends.check_lock(str(lock)) == 1
        out = capsys.readouterr().out
        assert f'requirement line not in the lock: httpx>=0.27  (asked for by {node})' in out
        assert 'warning: the lock records a requirement line no file asks for: gone==1' in out

    def test_check_fails_for_a_lock_of_another_python_or_none(self, exe_dir, no_index, capsys):
        _write(exe_dir / 'ai' / 'requirements.txt', 'pyjwt\n')

        assert depends.check_lock(str(exe_dir / 'lib' / 'constraints.lock')) == 1
        assert depends.check_lock(str(_lock(exe_dir, ['pyjwt'], python='2.7'))) == 1
        assert 'resolved for Python 2.7' in capsys.readouterr().out

    def test_check_fails_for_a_remote_include_the_lock_was_not_resolved_with(self, exe_dir, no_index, capsys):
        _write(exe_dir / 'ai' / 'requirements.txt', 'pyjwt\n-r https://u:t0ken@example.com/more.txt\n')
        lock = _lock(exe_dir, ['pyjwt'])

        assert depends.check_lock(str(lock)) == 1
        out = capsys.readouterr().out
        assert 'requirement line not in the lock: -r https://***@example.com/more.txt' in out and 't0ken' not in out

    def test_a_lock_cut_short_is_no_lock_and_the_install_says_so(self, exe_dir, monkeypatch, capsys, warnings_said):
        """A partial write keeps the whole header: without the body's digest every line would read as covered."""
        _write(exe_dir / 'ai' / 'requirements.txt', 'pyjwt\n')
        lock = _lock(exe_dir, ['pyjwt'], body='mcp==1.26.0\npyjwt==2.13.0\n')
        assert depends._read_lock(str(lock)) is not None
        text = lock.read_text(encoding='utf-8')
        lock.write_text(text[: text.index('pyjwt==2.13.0')], encoding='utf-8')
        compiled = []
        monkeypatch.setattr(
            depends, '_compile_constraints', lambda path, *a: (compiled.append(path), open(path, 'w').close())
        )
        monkeypatch.setattr(depends, 'updateProgress', lambda message: None)

        assert depends._read_lock(str(lock)) is None
        assert depends.check_lock(str(lock)) == 1
        assert 'does not match its header' in capsys.readouterr().out
        depends.ensure_constraints()
        assert len(compiled) == 1 and len(warnings_said) == 1
        assert 'resolving the whole requirement set' in warnings_said[0]

    def test_a_lock_edited_below_its_header_is_no_lock(self, exe_dir, no_index):
        lock = _lock(exe_dir, ['pyjwt'], body='pyjwt==2.13.0\n')
        lock.write_text(lock.read_text(encoding='utf-8').replace('pyjwt==2.13.0', 'pyjwt==2.14.0'), encoding='utf-8')

        assert depends._read_lock(str(lock)) is None

    def test_the_committed_lock_matches_its_own_digest(self):
        """The lock this change ships reads as a lock: its header's digest is its body's."""
        shipped = os.path.join(os.path.dirname(depends.__file__), 'constraints.lock')
        assert depends._read_lock(shipped) is not None

    def test_a_lock_that_is_not_utf8_is_no_lock(self, exe_dir, no_index, capsys):
        _write(exe_dir / 'ai' / 'requirements.txt', 'pyjwt\n')
        lock = exe_dir / 'lib' / 'constraints.lock'
        lock.parent.mkdir(parents=True, exist_ok=True)
        lock.write_bytes(b'# rocketride-constraints-lock: 1\n\xff\xfe not text\n')

        assert depends._read_lock(str(lock)) is None
        assert depends.check_lock(str(lock)) == 1
        assert 'Run ./builder server:refresh-lock' in capsys.readouterr().out

    def test_check_fails_when_the_bootstrap_pins_moved_since_the_refresh(self, exe_dir, no_index, capsys):
        _write(exe_dir / 'ai' / 'requirements.txt', 'pyjwt\n')
        lock = _lock(exe_dir, ['pyjwt'], bootstrap=['setuptools==1', 'uv==0.0.1', 'wheel==0.1'])

        assert depends.check_lock(str(lock)) == 1
        assert 'resolved within the bootstrap pins' in capsys.readouterr().out

    def test_refresh_resolves_the_set_universally_and_records_it(self, exe_dir, uv_runs):
        _write(exe_dir / 'ai' / 'requirements.txt', 'PyJWT\n')
        _write(exe_dir / 'ai' / 'overrides.txt', 'mcp>=2\n')
        _write(exe_dir / 'nodes' / 'x' / 'requirements.txt', 'httpx >= 0.27  # client\n')
        uv_runs.reply.output = '--index-url https://pypi.org/simple\nhttpx==0.28.1\npyjwt==2.13.0\n'
        out = exe_dir / 'committed' / 'constraints.lock'
        out.parent.mkdir()

        depends.refresh_lock(str(out))

        args = uv_runs[0]
        assert '--universal' in args and args[args.index('--python-version') + 1] == depends._python_minor()
        assert '--no-header' in args and '--override' in args
        assert args[args.index('-c') + 1] == 'bootstrap-pins.txt'
        lock = depends._read_lock(str(out))
        assert lock.requirements == {'pyjwt', 'httpx>=0.27'} and lock.overrides == {'mcp>=2'}
        assert lock.python == depends._python_minor() and lock.text.endswith('pyjwt==2.13.0\n')
        assert lock.bootstrap == set(depends._bootstrap_pins())
        assert depends.check_lock(str(out)) == 0

    def test_refresh_refuses_with_another_uv_before_resolving_anything(self, exe_dir, uv_runs, monkeypatch):
        """The header names the pinned uv as the resolver: a refresh run by another uv would record a falsehood."""
        _write(exe_dir / 'ai' / 'requirements.txt', 'PyJWT\n')
        monkeypatch.setattr(depends, '_uv_version', lambda: '0.9.0')
        out = exe_dir / 'committed' / 'constraints.lock'

        with pytest.raises(RuntimeError) as refused:
            depends.refresh_lock(str(out))

        pinned = depends._BOOTSTRAP_TOOL_VERSIONS['uv']
        assert f'resolved with uv {pinned}, and this engine has uv 0.9.0' in str(refused.value)
        assert f'uv=={pinned}' in str(refused.value)
        assert uv_runs == [] and not out.exists()

    def test_check_fails_for_a_local_include_that_is_not_there(self, exe_dir, no_index, capsys):
        """A missing include cannot be covered: it is kept as its own line, never read as an empty file."""
        node = _write(exe_dir / 'ai' / 'requirements.txt', 'pyjwt\n-r missing.txt\n')
        lock = _lock(exe_dir, ['pyjwt'])

        assert depends._file_lines(str(node)) == ['pyjwt', '-r missing.txt']
        assert depends.check_lock(str(lock)) == 1
        assert 'requirement line not in the lock: -r missing.txt' in capsys.readouterr().out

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
        lock = _lock(exe_dir, ['pyjwt'])

        monkeypatch.setenv('EXTRA', 'one')
        first = depends._verdict_key(str(node), str(lock))
        monkeypatch.setenv('EXTRA', 'two')
        second = depends._verdict_key(str(node), str(lock))

        assert first is not None and second is not None
        assert first != second, 'the verdict key did not notice the include moving'

        # And with nothing to expand it to, the key is refused rather than computed over
        # a path that names no file - which is what keeps a missing include resolving
        monkeypatch.delenv('EXTRA')
        assert depends._verdict_key(str(node), str(lock)) is None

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
        lock = _lock(exe_dir, ['pyjwt'])
        monkeypatch.setenv('EXTRA', 'extra')

        monkeypatch.setenv('WHEEL_URL', 'file:///wheels/demo-1.0-py3-none-any.whl')
        first = depends._verdict_key(str(node), str(lock))
        monkeypatch.setenv('WHEEL_URL', 'file:///wheels/demo-2.0-py3-none-any.whl')
        second = depends._verdict_key(str(node), str(lock))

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
        lock = _lock(exe_dir, ['pyjwt'])

        monkeypatch.setenv('WHEEL_URL', 'file:///wheels/demo-1.0-py3-none-any.whl')
        first = depends._verdict_key(str(node), str(lock))
        monkeypatch.setenv('WHEEL_URL', 'file:///wheels/demo-2.0-py3-none-any.whl')
        second = depends._verdict_key(str(node), str(lock))

        assert first is not None and second is not None
        assert first != second, 'the verdict key did not notice the wheel a plain line names moving'

    def test_the_constraints_cache_is_not_shared_by_two_values_of_one_variable(self, exe_dir, uv_runs):
        """
        The second cache the review named, keyed on the raw uncovered lines.

        `_constraints_for_uncovered` keys its result on the lock text, the overrides digest
        and the uncovered LINES as written. Two different values of a variable a line names
        leave those lines byte-identical, so both resolves would answer with one cached
        file - and the install that follows would be built against whichever value happened
        to resolve first.

        No network: the uv runs are stubbed by the fixture, as in the case above this one.
        """
        lock_file = _lock(exe_dir, ['pyjwt'])
        node = _write(exe_dir / 'store' / 'requirements.txt', 'demo @ ${WHEEL_URL}\n')
        (exe_dir / 'cache').mkdir(exist_ok=True)
        lock = depends.ConstraintsLock(str(lock_file), '3.12', '0.11.25', {'pyjwt'}, set(), 'pyjwt==2.13.0\n')
        line = ['demo @ ${WHEEL_URL}']

        import os as _os

        _os.environ['WHEEL_URL'] = 'file:///wheels/demo-1.0-py3-none-any.whl'
        try:
            first = depends._constraints_for_uncovered(lock, str(node), line, str(lock_file))
            _os.environ['WHEEL_URL'] = 'file:///wheels/demo-2.0-py3-none-any.whl'
            second = depends._constraints_for_uncovered(lock, str(node), line, str(lock_file))
        finally:
            _os.environ.pop('WHEEL_URL', None)

        assert first != second, 'both values of the variable were served one cached constraints file'

    def test_only_the_upper_case_form_uv_expands_is_expanded(self, exe_dir, no_index, monkeypatch):
        """
        ``${VAR}`` is expanded for the names uv expands, and no others.

        uv and pip expand a requirements file's ``${VAR}`` only where the name is upper
        case, digits and underscores. A helper that also expanded a lower-case name would
        read one file while the installer read another - the lock check would cover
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

    def test_an_include_naming_an_environment_variable_is_read_when_it_is_set(self, exe_dir, no_index, monkeypatch):
        """Both pip and uv expand ``${VAR}`` in a requirements file, an include's path included, so
        ``-r ${EXTRA}.txt`` names a real sibling and ITS lines are what the lock must cover. Kept as a
        directive instead, it went into the uncovered file in the cache folder and was resolved again
        from there - ``cache/extra.txt``, which is nowhere - so the install failed on a file that exists.
        """
        node = _write(exe_dir / 'ai' / 'requirements.txt', 'pyjwt\n-r ${EXTRA}.txt\n')
        _write(exe_dir / 'ai' / 'extra.txt', 'httpx\n')
        monkeypatch.setenv('EXTRA', 'extra')

        assert depends._file_lines(str(node)) == ['pyjwt', 'httpx']
        # The file it names is one of the files whose digest decides a rerun
        assert str(exe_dir / 'ai' / 'extra.txt') in depends._requirements_closure(str(node))

        # UNSET, it names no file and is kept as its own line, exactly as the
        # missing include above: nothing can cover it, and the check says so
        monkeypatch.delenv('EXTRA')
        assert depends._file_lines(str(node)) == ['pyjwt', '-r ${EXTRA}.txt']


@pytest.mark.usefixtures('site')
class TestConvergeInstalled:
    """At a process's first install, installed packages the lock pins otherwise move to it, before anything loads them."""

    def test_a_package_left_at_another_version_moves_once_before_any_install(self, exe_dir, site, uv_runs):
        _write(exe_dir / 'ai' / 'requirements.txt', 'pyjwt\n')
        _lock(exe_dir, ['pyjwt'], body='zstandard==0.26.0\npyjwt==2.13.0\n')
        _installed(site, 'zstandard', '0.25.0', top_level='zstandard_test_absent')
        uv_runs.reply.output = ''

        depends.ensure_constraints()
        depends.ensure_constraints()

        assert len(uv_runs) == 1
        args = uv_runs[0]
        assert args[1:4] == ['pip', 'install', 'zstandard'] and '-c' in args

    def test_a_second_process_finds_nothing_to_move(self, exe_dir, site, no_index, monkeypatch):
        _write(exe_dir / 'ai' / 'requirements.txt', 'pyjwt\n')
        _lock(exe_dir, ['pyjwt'], body='zstandard==0.26.0\npyjwt==2.13.0\n')
        _installed(site, 'zstandard', '0.26.0')

        depends.ensure_constraints()

    def test_a_package_already_imported_is_left_named_and_never_attempted(
        self, exe_dir, site, no_index, monkeypatch, warnings_said
    ):
        _write(exe_dir / 'ai' / 'requirements.txt', 'pyjwt\n')
        _lock(exe_dir, ['pyjwt'], body='loadedpkg==2.0\npyjwt==2.13.0\n')
        _installed(site, 'loadedpkg', '1.0', top_level='loadedpkg_mod')
        monkeypatch.setitem(sys.modules, 'loadedpkg_mod', SimpleNamespace())

        depends.ensure_constraints()

        assert len(warnings_said) == 1
        assert 'Already loaded in this process' in warnings_said[0] and 'loadedpkg 1.0' in warnings_said[0]

    def test_a_loaded_package_is_held_even_as_another_targets_dependency(
        self, exe_dir, site, uv_runs, monkeypatch, warnings_said
    ):
        """
        The package pyjwt is loaded and behind the lock; mcp is behind it too and depends on pyjwt. Dropping pyjwt from the
        targets alone would still let the lock's pin move it as mcp's dependency: the move's constraints hold it.
        """
        _write(exe_dir / 'ai' / 'requirements.txt', 'pyjwt\n')
        _lock(exe_dir, ['pyjwt'], body='mcp==1.26.0\npyjwt==2.13.0\n    # via mcp\n')
        _installed(site, 'pyjwt', '2.10.1', top_level='jwt_test_loaded')
        _installed(site, 'mcp', '1.20.0', top_level='mcp_test_absent')
        monkeypatch.setitem(sys.modules, 'jwt_test_loaded', SimpleNamespace())
        uv_runs.reply.output = ''

        depends.ensure_constraints()

        assert len(uv_runs) == 1
        args = uv_runs[0]
        assert args[1:4] == ['pip', 'install', 'mcp'] and 'pyjwt' not in args
        constraints = open(os.path.join(str(exe_dir), args[args.index('-c') + 1]), encoding='utf-8').read()
        assert 'pyjwt==2.10.1' in constraints.splitlines()
        assert 'pyjwt==2.13.0' not in constraints and 'mcp==1.26.0' in constraints.splitlines()
        assert 'pyjwt 2.10.1' in warnings_said[0]

    def test_with_nothing_loaded_the_move_installs_within_the_lock_itself(self, exe_dir, site, uv_runs):
        _write(exe_dir / 'ai' / 'requirements.txt', 'pyjwt\n')
        _lock(exe_dir, ['pyjwt'], body='mcp==1.26.0\npyjwt==2.13.0\n')
        _installed(site, 'mcp', '1.20.0', top_level='mcp_test_absent')
        uv_runs.reply.output = ''

        depends.ensure_constraints()

        args = uv_runs[0]
        assert os.path.normpath(os.path.join(str(exe_dir), args[args.index('-c') + 1])) == str(
            exe_dir / 'cache' / 'constraints.txt'
        )

    def test_the_engines_excludes_are_never_moved_nor_pulled_in(self, exe_dir, site, uv_runs):
        _write(exe_dir / 'ai' / 'requirements.txt', 'pyjwt\n')
        _lock(exe_dir, ['pyjwt'], body='easyocr==1.7.2\nopencv-python-headless==4.12.0.88\npyjwt==2.13.0\n')
        _installed(site, 'easyocr', '1.7.1', top_level='easyocr_test_absent')
        _installed(site, 'opencv-python-headless', '4.10.0.84', top_level='cv2_test_absent')
        uv_runs.reply.output = ''

        depends.ensure_constraints()

        assert len(uv_runs) == 1
        args = uv_runs[0]
        assert args[1:4] == ['pip', 'install', 'easyocr'] and 'opencv-python-headless' not in args
        excludes = open(os.path.join(str(exe_dir), args[args.index('--excludes') + 1]), encoding='utf-8').read()
        assert 'opencv-python-headless' in excludes.split() and 'uv' in excludes.split()

    @staticmethod
    def _beautifulsoup(site):
        """beautifulsoup4 as its wheel installs it: no top_level.txt, imported as bs4, named only by its RECORD."""
        info = site / 'beautifulsoup4-4.12.3.dist-info'
        info.mkdir()
        (info / 'RECORD').write_text(
            'bs4/__init__.py,sha256=x,1\nbs4/element.py,sha256=y,2\nbeautifulsoup4-4.12.3.dist-info/RECORD,,\n',
            encoding='utf-8',
        )

    def test_a_loaded_package_named_only_by_its_record_is_held(
        self, exe_dir, site, uv_runs, monkeypatch, warnings_said
    ):
        """beautifulsoup4 imports as bs4 and ships no top_level.txt: its RECORD is what names the module."""
        _write(exe_dir / 'ai' / 'requirements.txt', 'pyjwt\n')
        _lock(exe_dir, ['pyjwt'], body='beautifulsoup4==4.13.4\nmcp==1.26.0\npyjwt==2.13.0\n')
        self._beautifulsoup(site)
        _installed(site, 'mcp', '1.20.0', top_level='mcp_test_absent')
        monkeypatch.setitem(sys.modules, 'bs4', SimpleNamespace())
        uv_runs.reply.output = ''

        assert depends._import_names(str(site / 'beautifulsoup4-4.12.3.dist-info'), 'beautifulsoup4') == ['bs4']
        depends.ensure_constraints()

        (args,) = uv_runs
        assert args[1:4] == ['pip', 'install', 'mcp'] and 'beautifulsoup4' not in args
        assert 'beautifulsoup4 4.12.3' in warnings_said[0]
        # Held as a target at its installed version, so the resolve checks its requirements too
        assert 'beautifulsoup4==4.12.3' in args

    def test_a_package_held_at_two_starts_in_a_row_is_said_to_never_move_there(
        self, exe_dir, site, uv_runs, monkeypatch, warnings_said
    ):
        _write(exe_dir / 'ai' / 'requirements.txt', 'pyjwt\n')
        _lock(exe_dir, ['pyjwt'], body='beautifulsoup4==4.13.4\npyjwt==2.13.0\n')
        self._beautifulsoup(site)
        monkeypatch.setitem(sys.modules, 'bs4', SimpleNamespace())

        depends.ensure_constraints()
        monkeypatch.setattr(depends, '_converged', False)  # the next start of the same kind of process
        depends.ensure_constraints()

        assert len(warnings_said) == 2
        assert 'Held at the previous start' not in warnings_said[0]
        assert (
            'Held at the previous start as well: beautifulsoup4' in warnings_said[1]
            and 'never moves them' in warnings_said[1]
        )

    @pytest.mark.parametrize('outer', [False, True], ids=['no-heartbeat-yet', 'inside-an-install'])
    def test_the_move_keeps_the_heartbeat_running_and_never_stops_an_outer_one(
        self, exe_dir, site, uv_runs, monkeypatch, outer
    ):
        """A move can download for minutes before the install's own heartbeat starts: it runs one of its own meanwhile."""
        _write(exe_dir / 'ai' / 'requirements.txt', 'pyjwt\n')
        _lock(exe_dir, ['pyjwt'], body='mcp==1.26.0\npyjwt==2.13.0\n')
        _installed(site, 'mcp', '1.20.0', top_level='mcp_test_absent')
        uv_runs.reply.output = ''
        events = []
        monkeypatch.setattr(depends, '_start_heartbeat', lambda: events.append('start'))
        monkeypatch.setattr(depends, '_stop_heartbeat', lambda: events.append('stop'))
        monkeypatch.setattr(depends, '_heartbeat_thread', object() if outer else None)
        real_run = depends.subprocess.run
        monkeypatch.setattr(depends.subprocess, 'run', lambda *a, **k: (events.append('uv'), real_run(*a, **k))[1])

        depends.ensure_constraints()

        assert events == (['uv'] if outer else ['start', 'uv', 'stop'])

    def test_the_exclude_hooks_apply_to_a_move(self, exe_dir, site, uv_runs):
        """The model server's hook forbids torch: a move neither targets it nor lets a target pull it in."""
        _write(
            exe_dir / 'ai' / 'common' / 'torch' / '_depends_hooks.py', "def excludes(packages):\n    return ['torch']\n"
        )
        _write(exe_dir / 'ai' / 'requirements.txt', 'pyjwt\n')
        _lock(exe_dir, ['pyjwt'], body='mcp==1.26.0\npyjwt==2.13.0\ntorch==2.9.1\n')
        _installed(site, 'mcp', '1.20.0', top_level='mcp_test_absent')
        _installed(site, 'torch', '2.8.0', top_level='torch_test_absent')
        uv_runs.reply.output = ''

        depends.ensure_constraints()

        (args,) = uv_runs
        assert args[1:4] == ['pip', 'install', 'mcp'] and 'torch' not in args
        combined = [
            args[i + 1]
            for i, a in enumerate(args)
            if a == '--excludes' and args[i + 1].endswith('excludes-combined.txt')
        ]
        assert combined and 'torch' in open(os.path.join(str(exe_dir), combined[0]), encoding='utf-8').read().split()

    def test_a_hook_that_refuses_skips_the_move_and_says_why(self, exe_dir, site, uv_runs, warnings_said):
        _write(
            exe_dir / 'ai' / 'common' / 'torch' / '_depends_hooks.py',
            "def excludes(packages):\n    raise ValueError('no valid set in this mode')\n",
        )
        _write(exe_dir / 'ai' / 'requirements.txt', 'pyjwt\n')
        _lock(exe_dir, ['pyjwt'], body='mcp==1.26.0\npyjwt==2.13.0\n')
        _installed(site, 'mcp', '1.20.0', top_level='mcp_test_absent')

        depends.ensure_constraints()

        assert uv_runs == []
        assert 'an exclude hook refused' in warnings_said[0] and 'no valid set in this mode' in warnings_said[0]

    def test_an_unreachable_index_starts_on_what_is_installed_and_says_which(
        self, exe_dir, site, uv_runs, warnings_said
    ):
        _write(exe_dir / 'ai' / 'requirements.txt', 'pyjwt\n')
        _lock(exe_dir, ['pyjwt'], body='zstandard==0.26.0\npyjwt==2.13.0\n')
        _installed(site, 'zstandard', '0.25.0', top_level='zstandard_test_absent')
        uv_runs.reply = SimpleNamespace(returncode=1, stdout='', stderr='network unreachable', output='')

        assert depends.ensure_constraints() == str(exe_dir / 'cache' / 'constraints.txt')

        assert len(warnings_said) == 1 and 'zstandard' in warnings_said[0]
        assert 'stay at versions the constraints lock does not pin' in warnings_said[0]

    def test_the_move_copies_its_files_and_never_links_them(self, exe_dir, site, uv_runs):
        _write(exe_dir / 'ai' / 'requirements.txt', 'pyjwt\n')
        _lock(exe_dir, ['pyjwt'], body='zstandard==0.26.0\npyjwt==2.13.0\n')
        _installed(site, 'zstandard', '0.25.0', top_level='zstandard_test_absent')
        uv_runs.reply.output = ''

        depends.ensure_constraints()

        (args,) = uv_runs
        assert args[1:3] == ['pip', 'install'] and args[args.index('--link-mode') + 1] == 'copy'

    def test_a_version_any_platform_of_the_lock_pins_is_left_alone(self, exe_dir, site, no_index):
        _write(exe_dir / 'ai' / 'requirements.txt', 'pyjwt\n')
        body = "numpy==2.3.5 ; python_full_version < '3.13'\nnumpy==2.5.5 ; python_full_version >= '3.13'\n"
        _lock(exe_dir, ['pyjwt'], body=body)
        _installed(site, 'numpy', '2.5.5')

        depends.ensure_constraints()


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
        monkeypatch.setattr(depends, 'ensure_constraints', lambda *a, **k: None)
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


class TestRunConstraints:
    """A run solves the requirements of its published nodes around the server's pins."""

    @pytest.fixture
    def solver(self, exe_dir, monkeypatch):
        """A uv compile that refuses two pins of one package, held ones included, and emits its index like uv."""
        seen = []

        def pins(path):
            return [
                line
                for line in open(path, encoding='utf-8').read().splitlines()
                if '==' in line and not line.startswith('#')
            ]

        def fake_compile(constraints_path, combined_path, overrides_path=None, pinned=None):
            combined = combined_path
            seen.append(open(combined, encoding='utf-8').read())
            solved, held = pins(combined), pins(pinned) if pinned else []
            if len({pin.split('==')[0] for pin in solved + held}) != len(set(solved + held)):
                raise RuntimeError('Failed to compile constraints: Because shared==1 and shared==2 conflict')
            with open(constraints_path, 'w', encoding='utf-8') as f:
                f.write('--index-url https://pypi.org/simple\n' + '\n'.join(solved) + '\n')

        monkeypatch.setattr(depends, '_compile_constraints', fake_compile)
        monkeypatch.setattr(depends, 'bootstrap', lambda: None)
        monkeypatch.setattr(depends, 'updateProgress', lambda message: None)
        monkeypatch.setattr(depends, '_run_state', None)
        # The server's solve is refused without ai's requirements among its files
        _write(exe_dir / 'ai' / 'requirements.txt', 'base==1\n')
        return seen

    def _node(self, exe_dir, name, text):
        # Where place() unpacks a published node; its digest marker keeps it out of the server's own solve
        _write(exe_dir / 'nodes' / name / '.rrnode.sha256', 'digest\n')
        _write(exe_dir / 'nodes' / name / 'requirements.txt', text)
        return str(exe_dir / 'nodes' / name)

    def test_a_run_solves_only_its_nodes_and_keeps_the_servers_pins(self, exe_dir, solver):
        a = self._node(exe_dir, 'llm_a', 'alpha==1\n')

        constraints = depends.ensure_run_constraints([a])

        assert 'base==1' not in solver[-1]  # the server's files are not solved again
        assert open(constraints).read() == '--index-url https://pypi.org/simple\nalpha==1\n\nbase==1\n'
        assert depends._run_state[0] == constraints

    def test_the_same_nodes_are_solved_once(self, exe_dir, solver):
        a = self._node(exe_dir, 'llm_a', 'alpha==1\n')
        depends.ensure_run_constraints([a])
        depends._run_state = None

        depends.ensure_run_constraints([a])

        assert len(solver) == 2  # the server's own, then this run's

    def test_two_nodes_that_pin_one_package_differently_fail_only_together(self, exe_dir, solver):
        a = self._node(exe_dir, 'store_a', 'shared==1\n')
        b = self._node(exe_dir, 'store_b', 'shared==2\n')

        depends.ensure_run_constraints([a])
        depends.ensure_run_constraints([b])
        with pytest.raises(
            depends.RequirementsConflict, match='store_a and store_b cannot be installed together: Because'
        ):
            depends.ensure_run_constraints([a, b])
        assert depends._run_state is None

    def test_a_node_that_cannot_be_installed_with_the_server_is_named(self, exe_dir, solver):
        bad = self._node(exe_dir, 'llm_bad', 'base==2\n')

        with pytest.raises(depends.RequirementsConflict, match='llm_bad cannot be installed with the server'):
            depends.ensure_run_constraints([bad])

    def test_the_probes_that_name_a_conflict_solve_with_the_runs_overrides(self, exe_dir, solver, monkeypatch):
        a = self._node(exe_dir, 'store_a', 'shared==1\n')
        b = self._node(exe_dir, 'store_b', 'shared==2\n')
        _write(exe_dir / 'nodes' / 'store_a' / 'overrides.txt', 'beta==3\n')
        depends.ensure_constraints()
        compile_, applied = depends._compile_constraints, []

        def compile_with(*args, **kwargs):
            applied.append(depends._active_overrides_path())
            return compile_(*args, **kwargs)

        monkeypatch.setattr(depends, '_compile_constraints', compile_with)
        with pytest.raises(depends.RequirementsConflict, match='store_a and store_b'):
            depends.ensure_run_constraints([a, b])

        # The failed solve and every probe after it apply the run's overrides, which the end clears
        assert len(applied) > 1 and set(applied) == {applied[0]} != {depends._get_overrides_path()}
        assert depends._run_state is None

    def test_installs_after_the_solve_use_the_runs_constraints_and_overrides(self, exe_dir, solver, monkeypatch):
        a = self._node(exe_dir, 'llm_a', 'alpha==1\n')
        _write(exe_dir / 'nodes' / 'llm_a' / 'overrides.txt', 'beta==3\n')
        installs = []
        monkeypatch.setattr(depends, '_install_requirements', lambda path, constraints: installs.append(constraints))
        monkeypatch.setattr(depends, '_apply_pywin32_hack', lambda: None)
        constraints = depends.ensure_run_constraints([a])

        depends.depends(str(exe_dir / 'nodes' / 'llm_a' / 'requirements.txt'))

        assert installs == [constraints]
        assert open(depends._active_overrides_path()).read().endswith('beta==3\n\n')

    def test_a_run_with_no_python_node_files_keeps_the_servers_constraints(self, exe_dir, solver):
        assert depends.ensure_run_constraints([]) == depends._get_constraints_path()
        assert depends._run_state is None

    def test_a_run_with_no_node_files_after_one_with_them_installs_with_the_servers_again(self, exe_dir, solver):
        depends.ensure_run_constraints([self._node(exe_dir, 'llm_a', 'alpha==1\n')])

        assert depends.ensure_run_constraints([]) == depends._get_constraints_path()
        assert depends._run_state is None

    def test_the_heartbeat_keeps_the_run_starting_while_it_solves(self, exe_dir, solver, monkeypatch):
        order = []
        compile_ = depends._compile_constraints
        monkeypatch.setattr(depends, '_start_heartbeat', lambda: order.append('start'))
        monkeypatch.setattr(depends, '_stop_heartbeat', lambda: order.append('stop'))
        monkeypatch.setattr(depends, '_compile_constraints', lambda *a, **k: order.append('solve') or compile_(*a, **k))

        depends.ensure_run_constraints([self._node(exe_dir, 'llm_a', 'alpha==1\n')])

        # The server's own solve is cached already; only the run's runs under the heartbeat
        assert order[-3:] == ['start', 'solve', 'stop']

    def test_a_solve_cut_short_leaves_no_constraints_a_later_run_would_reuse(self, exe_dir, solver, monkeypatch):
        a = self._node(exe_dir, 'llm_a', 'alpha==1\n')
        depends.ensure_constraints()

        def killed(src, dst):
            raise KeyboardInterrupt  # the process stops between the solve and the move

        monkeypatch.setattr(depends.os, 'replace', killed)
        with pytest.raises(KeyboardInterrupt):
            depends.ensure_run_constraints([a])

        assert not glob.glob(str(exe_dir / 'cache' / '**' / 'runs' / '*' / 'constraints.txt'), recursive=True)


def test_a_run_solve_holds_the_servers_pins_on_the_uv_command_line(exe_dir, monkeypatch):
    """The run's compile passes the server's constraints to uv with -c, so no server pin can move."""
    calls = []
    monkeypatch.setattr(depends, '_uv_available', lambda: True)
    monkeypatch.setattr(depends, '_uv_abs_path', lambda: 'uv')
    monkeypatch.setattr(depends, 'updateProgress', lambda message: None)
    monkeypatch.setattr(
        depends.subprocess, 'run', lambda args, **kwargs: calls.append(args) or SimpleNamespace(returncode=0)
    )
    baseline = _write(exe_dir / 'cache' / 'constraints.txt', 'base==1\n')

    depends._compile_constraints(
        str(exe_dir / 'run.txt'), str(exe_dir / 'combined.txt'), str(exe_dir / 'overrides.txt'), pinned=str(baseline)
    )

    (args,) = calls
    assert args[args.index('-c') + 1] == os.path.join('cache', 'constraints.txt')
    assert args[args.index('--output-file') + 1] == str(exe_dir / 'run.txt')
