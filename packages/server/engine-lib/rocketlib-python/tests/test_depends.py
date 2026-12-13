"""Unit tests for rocketlib depends.py — the runtime dependency installer.

These exercise the pure, filesystem-level logic (requirement discovery, the
constraints cache key, the combined-requirements file, uv argument building)
without uv, pip, or a network. Every test redirects the "engine executable
directory" into ``tmp_path`` so nothing touches a real engine cache.
"""

import os
import sys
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

    def test_a_downloaded_nodes_requirement_and_override_files_are_inputs(self, exe_dir):
        """A node a run downloaded (its folder holds the package digest marker) is found like any other node."""
        _write(exe_dir / 'nodes' / 'llm_x' / '.rrnode.sha256', 'abc\n')
        _write(exe_dir / 'nodes' / 'llm_x' / 'requirements.txt', 'alpha\n')
        _write(exe_dir / 'nodes' / 'llm_x' / 'overrides.txt', 'beta>=2\n')
        _write(exe_dir / 'nodes' / 'llm_x' / 'sub' / 'requirements_gpu.txt', 'gamma\n')

        requirements = {os.path.relpath(f, exe_dir) for f in depends._find_requirement_files()}
        overrides = {os.path.relpath(f, exe_dir) for f in depends._find_override_files()}

        assert requirements == {
            os.path.join('nodes', 'llm_x', 'requirements.txt'),
            os.path.join('nodes', 'llm_x', 'sub', 'requirements_gpu.txt'),
        }
        assert overrides == {os.path.join('nodes', 'llm_x', 'overrides.txt')}

    def test_the_hash_changes_when_a_node_folder_appears(self, exe_dir):
        _write(exe_dir / 'ai' / 'requirements.txt', 'pyjwt\n')
        before = depends._compute_hash(depends._find_requirement_files(), depends._find_override_files())

        _write(exe_dir / 'nodes' / 'llm_x' / '.rrnode.sha256', 'abc\n')
        _write(exe_dir / 'nodes' / 'llm_x' / 'requirements.txt', 'alpha\n')

        assert depends._compute_hash(depends._find_requirement_files(), depends._find_override_files()) != before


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

    def test_a_downloaded_node_appearing_recompiles_from_the_larger_set(self, exe_dir, compile_calls):
        _write(exe_dir / 'ai' / 'requirements.txt', 'pyjwt\n')
        depends.ensure_constraints()

        _write(exe_dir / 'nodes' / 'llm_x' / '.rrnode.sha256', 'abc\n')
        node_requirements = _write(exe_dir / 'nodes' / 'llm_x' / 'requirements.txt', 'alpha==1\n')
        node_overrides = _write(exe_dir / 'nodes' / 'llm_x' / 'overrides.txt', 'beta>=2\n')
        depends.ensure_constraints()

        assert len(compile_calls) == 2
        combined = (exe_dir / 'cache' / 'combined.txt').read_text(encoding='utf-8')
        assert f'# Source: {node_requirements}\nalpha==1\n' in combined
        overrides = (exe_dir / 'cache' / 'overrides-combined.txt').read_text(encoding='utf-8')
        assert f'# Source: {node_overrides}\nbeta>=2\n' in overrides

    def test_nothing_changed_compiles_nothing_again_with_a_downloaded_node_in_the_set(self, exe_dir, compile_calls):
        _write(exe_dir / 'ai' / 'requirements.txt', 'pyjwt\n')
        _write(exe_dir / 'nodes' / 'llm_x' / '.rrnode.sha256', 'abc\n')
        node_requirements = _write(exe_dir / 'nodes' / 'llm_x' / 'requirements.txt', 'alpha==1\n')

        depends.ensure_constraints()
        depends.ensure_constraints(str(node_requirements))
        depends.ensure_constraints()

        assert len(compile_calls) == 1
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

        def compile_(constraints_path, *inputs):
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
        events = []
        monkeypatch.setattr(depends, 'updateProgress', lambda message: None)
        monkeypatch.setattr(depends, '_start_heartbeat', lambda: events.append('start'))
        monkeypatch.setattr(depends, '_stop_heartbeat', lambda: events.append('stop'))
        monkeypatch.setattr(depends, '_heartbeat_thread', None)
        monkeypatch.setattr(depends, '_conflict', lambda req_files, override_files: None)

        def compile_fails(*args):
            raise RuntimeError('Failed to compile constraints')

        monkeypatch.setattr(depends, '_compile_constraints', compile_fails)
        real_remove = os.remove

        def remove(path):
            if str(path).endswith('.tmp'):
                raise PermissionError(path)
            real_remove(path)

        monkeypatch.setattr(depends.os, 'remove', remove)

        with pytest.raises(RuntimeError, match='Failed to compile constraints'):
            depends.ensure_constraints()

        assert events == ['start', 'stop']

    def test_a_requirement_file_gone_since_it_was_found_is_a_failed_compile(self, exe_dir, compile_calls, monkeypatch):
        """Another run replacing a node's folder can take a found file away: refused as a compile, not an OSError."""
        ai_requirements = _write(exe_dir / 'ai' / 'requirements.txt', 'pyjwt\n')
        gone = str(exe_dir / 'nodes' / 'llm_x' / 'requirements.txt')
        monkeypatch.setattr(depends, '_find_requirement_files', lambda: [str(ai_requirements), gone])

        with pytest.raises(Exception) as caught:
            depends.ensure_constraints()

        assert isinstance(caught.value, RuntimeError)
        assert 'llm_x' in str(caught.value)
        assert compile_calls == []
        assert not (exe_dir / 'cache' / 'combined.txt.tmp').exists()
        assert not (exe_dir / 'cache' / 'requirements.hash').exists()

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

    def test_a_node_replaced_while_the_constraints_compile_saves_no_key_for_the_version_hashed(
        self, exe_dir, monkeypatch
    ):
        """Another run swaps a node's folder under its own lock: constraints of v2 are never kept under v1's key."""
        monkeypatch.setattr(depends, 'updateProgress', lambda message: None)
        _write(exe_dir / 'ai' / 'requirements.txt', 'pyjwt\n')
        node_requirements = _write(exe_dir / 'nodes' / 'llm_x' / 'requirements.txt', 'shared==1\n')
        compiled = []

        def compile_(constraints_path, combined_path, overrides_path):
            # The other run's swap lands after this call hashed v1 and before its inputs are read
            if not compiled:
                node_requirements.write_text('shared==2\n', encoding='utf-8')
                depends._combine_requirements(depends._find_requirement_files(), combined_path)
            with open(combined_path, encoding='utf-8') as f:
                compiled.append('shared==2' if 'shared==2' in f.read() else 'shared==1')
            with open(constraints_path, 'w', encoding='utf-8') as f:
                f.write(compiled[-1] + '\n')

        monkeypatch.setattr(depends, '_compile_constraints', compile_)
        depends.ensure_constraints()
        assert compiled == ['shared==2']

        # v1 is back (a run of an owner served v1): its set is compiled, not answered from v2's constraints
        node_requirements.write_text('shared==1\n', encoding='utf-8')
        constraints = depends.ensure_constraints()

        assert compiled == ['shared==2', 'shared==1']
        with open(constraints, encoding='utf-8') as f:
            assert f.read() == 'shared==1\n'

    def test_a_swap_that_fails_after_the_compile_leaves_no_key_of_the_previous_set(
        self, exe_dir, compile_calls, monkeypatch
    ):
        """The compile has replaced the constraints by then: the previous set's key must not answer for them."""
        _write(exe_dir / 'ai' / 'requirements.txt', 'pyjwt\n')
        _write(exe_dir / 'ai' / 'overrides.txt', 'pyjwt>=2\n')
        depends.ensure_constraints()
        node_requirements = _write(exe_dir / 'nodes' / 'llm_x' / 'requirements.txt', 'alpha==1\n')
        real_replace = os.replace
        refuse = [True]

        def replace(source, target):
            if refuse[0] and str(target).endswith('overrides-combined.txt'):
                raise PermissionError(target)
            real_replace(source, target)

        monkeypatch.setattr(depends.os, 'replace', replace)
        with pytest.raises(PermissionError):
            depends.ensure_constraints()
        assert len(compile_calls) == 2
        refuse[0] = False

        # The previous set again: its constraints were overwritten, so it is compiled, not read from the cache
        node_requirements.unlink()
        depends.ensure_constraints()

        assert len(compile_calls) == 3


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


class TestDepends:
    def test_missing_requirements_file_returns_before_bootstrapping(self, tmp_path, monkeypatch):
        monkeypatch.setattr(depends, 'bootstrap', lambda: pytest.fail('bootstrap must not run'))
        monkeypatch.setattr(depends, 'ensure_constraints', lambda: pytest.fail('constraints must not run'))

        depends.depends(str(tmp_path / 'does-not-exist.txt'))


# =============================================================================
# Requirement lines, redaction and environment references
# =============================================================================

#: The ai package of this source tree, whose message sanitizer the resolver tail uses
_TREE_AI = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..', '..', 'ai', 'src', 'ai'))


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


class TestConflict:
    """A compile of the found set that fails names the node, or the two nodes, the set cannot be installed with."""

    @pytest.fixture
    def solver(self, exe_dir, monkeypatch):
        """
        A uv compile that refuses two pins of one package, as uv's resolver does; returns the pins of every compile.

        Its failure reads as _compile_constraints() reports one: the prefix, then the resolver's last lines.
        """
        compiled = []

        def pins(path):
            with open(path, encoding='utf-8') as f:
                return sorted({line.strip() for line in f if '==' in line and not line.startswith('#')})

        def fake_compile(constraints_path, combined_path, overrides_path):
            solved = pins(combined_path)
            compiled.append(solved)
            names = [pin.split('==')[0] for pin in solved]
            clashing = [pin for pin in solved if names.count(pin.split('==')[0]) > 1]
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
        """A node a run downloaded: its folder under nodes/, its package digest marker and its requirements."""
        _write(exe_dir / 'nodes' / name / '.rrnode.sha256', 'digest\n')
        return _write(exe_dir / 'nodes' / name / 'requirements.txt', text)

    def test_a_node_that_cannot_be_installed_with_the_engine_is_named(self, exe_dir, solver):
        self._node(exe_dir, 'acme__good', 'alpha==1\n')
        self._node(exe_dir, 'acme__old_base', 'base==2\n')

        with pytest.raises(depends.RequirementsConflict) as conflict:
            depends.ensure_constraints()

        assert (
            str(conflict.value)
            == 'acme__old_base cannot be installed with the engine: Because base==1 and base==2 conflict'
        )
        # The full set, the engine alone, then each node with it: the good one is probed and not named
        assert solver[1:] == [['base==1'], ['alpha==1', 'base==1'], ['base==1', 'base==2']]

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
        # The full set, the engine alone, then each of the 13 nodes alone: no pair
        assert len(solver) == 1 + 1 + 13

    def test_probes_that_outlast_their_time_name_no_node_and_the_resolver_error_stands(
        self, exe_dir, solver, monkeypatch
    ):
        """The probes run under install.lock: past their time no further one starts."""
        clock = [0.0]
        compile_ = depends._compile_constraints

        def slow_compile(constraints_path, combined_path, overrides_path):
            clock[0] += 50
            return compile_(constraints_path, combined_path, overrides_path)

        monkeypatch.setattr(depends, '_compile_constraints', slow_compile)
        # depends' own view of the clock only, each compile taking 50s of it
        monkeypatch.setattr(depends, 'time', SimpleNamespace(monotonic=lambda: clock[0]))
        # raising=False: the case runs, and fails on its assertions, on a depends that has no budget
        monkeypatch.setattr(depends, '_CONFLICT_BUDGET_SECONDS', 100, raising=False)
        self._node(exe_dir, 'store_a', 'shared==1\n')
        self._node(exe_dir, 'store_b', 'shared==2\n')
        self._node(exe_dir, 'store_c', 'gamma==1\n')

        with pytest.raises(RuntimeError) as failed:
            depends.ensure_constraints()

        assert not isinstance(failed.value, depends.RequirementsConflict)
        assert str(failed.value) == 'Failed to compile constraints: Because shared==1 and shared==2 conflict'
        # The full set, then the engine alone and store_a (100s of probes): the time is up, store_b is not probed
        assert len(solver) == 3

    def test_a_probe_that_cannot_write_its_files_leaves_the_resolver_error(self, exe_dir, solver, monkeypatch):
        """The probes only add a name: an OSError of theirs must not replace the refusal callers act on."""
        self._node(exe_dir, 'store_a', 'shared==1\n')
        self._node(exe_dir, 'store_b', 'shared==2\n')

        def probe_cannot_write(req_files, override_files):
            raise PermissionError('probe-combined.txt')

        monkeypatch.setattr(depends, '_probe', probe_cannot_write)

        with pytest.raises(Exception) as failed:
            depends.ensure_constraints()

        assert isinstance(failed.value, RuntimeError)
        assert str(failed.value) == 'Failed to compile constraints: Because shared==1 and shared==2 conflict'

    def test_a_failure_of_the_engine_alone_names_no_node(self, exe_dir, solver):
        """An index that cannot be reached, or the engine's own files at odds, is no node's doing."""
        _write(exe_dir / 'ai' / 'requirements.txt', 'base==1\nbase==2\n')
        self._node(exe_dir, 'llm_x', 'alpha==1\n')

        with pytest.raises(RuntimeError) as failed:
            depends.ensure_constraints()

        assert not isinstance(failed.value, depends.RequirementsConflict)
        assert str(failed.value) == 'Failed to compile constraints: Because base==1 and base==2 conflict'
        # The full set, then the engine alone, which fails too: no node is probed
        assert len(solver) == 2

    def test_a_set_with_no_node_file_is_not_probed(self, exe_dir, solver):
        _write(exe_dir / 'ai' / 'requirements.txt', 'base==1\nbase==2\n')
        _write(exe_dir / 'nodes' / 'requirements.txt', 'numpy==2\n')  # the nodes root's baseline: no node folder

        with pytest.raises(RuntimeError) as failed:
            depends.ensure_constraints()

        assert not isinstance(failed.value, depends.RequirementsConflict)
        assert len(solver) == 1

    def test_a_nodes_override_is_probed_with_that_node_only(self, exe_dir, solver, monkeypatch):
        """An override file belongs to its node folder: the probe of another node does not carry it."""
        overrides_seen = []
        compile_ = depends._compile_constraints

        def compile_recording_overrides(constraints_path, combined_path, overrides_path):
            with open(overrides_path, encoding='utf-8') as f:
                overrides_seen.append('beta==3' in f.read())
            return compile_(constraints_path, combined_path, overrides_path)

        monkeypatch.setattr(depends, '_compile_constraints', compile_recording_overrides)
        self._node(exe_dir, 'acme__a', 'alpha==1\n')
        _write(exe_dir / 'nodes' / 'acme__a' / 'overrides.txt', 'beta==3\n')
        self._node(exe_dir, 'acme__b', 'base==2\n')

        with pytest.raises(depends.RequirementsConflict, match='^acme__b cannot be installed with the engine: '):
            depends.ensure_constraints()

        # The full set carries it, the engine alone does not, acme__a's probe does, acme__b's does not
        assert overrides_seen == [True, False, True, False]
