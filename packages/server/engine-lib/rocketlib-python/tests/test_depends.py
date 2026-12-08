"""Unit tests for rocketlib depends.py — the runtime dependency installer.

These exercise the pure, filesystem-level logic (requirement discovery, the
constraints cache key, the combined-requirements file, uv argument building)
without uv, pip, or a network. Every test redirects the "engine executable
directory" into ``tmp_path`` so nothing touches a real engine cache.
"""

import os
from types import SimpleNamespace

import pytest

import depends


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
        before = depends._compute_hash(shipped)

        _write(exe_dir / 'nodes' / 'llm_x' / '.rrnode.sha256', 'abc')
        _write(exe_dir / 'nodes' / 'llm_x' / 'requirements.txt')
        _write(exe_dir / 'nodes' / 'llm_x' / 'overrides.txt')
        _write(exe_dir / 'nodes' / 'llm_x' / 'sub' / 'requirements_gpu.txt')

        assert depends._compute_hash(depends._find_requirement_files() + depends._find_override_files()) == before


class TestComputeHash:
    def test_stable_for_same_inputs_and_order_independent(self, tmp_path):
        a = _write(tmp_path / 'a.txt', 'one\n')
        b = _write(tmp_path / 'b.txt', 'two\n')

        assert depends._compute_hash([str(a), str(b)]) == depends._compute_hash([str(b), str(a)])

    def test_changes_when_a_file_grows(self, tmp_path):
        a = _write(tmp_path / 'a.txt', 'one\n')
        before = depends._compute_hash([str(a)])

        a.write_text('one\ntwo\n', encoding='utf-8')

        assert depends._compute_hash([str(a)]) != before

    def test_changes_when_a_file_is_added(self, tmp_path):
        a = _write(tmp_path / 'a.txt', 'one\n')
        b = _write(tmp_path / 'b.txt', 'two\n')

        assert depends._compute_hash([str(a)]) != depends._compute_hash([str(a), str(b)])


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
