# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Pytest configuration and fixtures for node integration tests.

This module provides:
- Server availability checking
- RocketRideClient fixtures
- Dynamic test generation from service.json 'test' configs

Configuration via environment variables:
    ROCKETRIDE_URI           - Server URI (default: http://127.0.0.1:5565)
    ROCKETRIDE_APIKEY        - API key for authentication (default: MYAPIKEY)
    ROCKETRIDE_INCLUDE_SKIP  - Comma-separated node names to opt into (e.g. embedding_image,ocr).
                               Use to run skip_nodes when explicitly requested.
    ROCKETRIDE_TEST_DEVICE, ROCKETRIDE_TEST_VRAM_GB, ROCKETRIDE_TEST_RAM_GB
                             - Describe the test server's hardware instead of probing this machine.
    ROCKETRIDE_TEST_HARDWARE_STRICT - Fail (instead of skip) tests whose requiresHardware is not met.
    ROCKETRIDE_TEST_HW_LANES - Heavy tests allowed to run at once under xdist: 1 (default), N, or auto.

Running tests:
    # Run all tests (requires server)
    builder nodes:test

    # Run contract tests only (no server needed)
    pytest nodes/test/test_contracts.py -v

    # Run dynamic node tests
    pytest nodes/test/test_dynamic.py -v
"""

import os
import asyncio
import contextlib
import pytest
import pytest_asyncio
from pathlib import Path
from typing import Dict, Any, List, Optional, Set


# A store of the run's own. Without RR_STORE_URL the server code keeps its store under the
# user's home (~/.rocketlib/store), the developer's own. The same lines sit in the conftest.py
# of every pytest root, since no module is importable from all of them: packages/ai/tests,
# nodes/test, packages/client-python/tests, packages/client-mcp/tests,
# packages/rocketlib/tests, tools/contract_checks/test,
# tools/sync_models/test and tests/.
def _own_store() -> str:
    """Name a fresh, empty store for the run when the runner named none; return it, or '' when the runner did.

    Set in os.environ as this conftest loads, before xdist starts its workers, so the
    workers and every process a test starts inherit it. A value the runner set is kept.
    """
    import os
    import tempfile

    if os.environ.get('RR_STORE_URL'):
        return ''
    os.environ['RR_STORE_URL'] = 'filesystem://' + Path(tempfile.mkdtemp(prefix='rr-test-store-')).as_posix()
    return os.environ['RR_STORE_URL']


_OWN_STORE = _own_store()


@pytest.hookimpl(trylast=True, specname='pytest_configure')
def pytest_configure_own_store(config: pytest.Config) -> None:
    """Say once, at the top of the run, which store it uses when this conftest named it."""
    reporter = config.pluginmanager.get_plugin('terminalreporter')
    if _OWN_STORE and reporter is not None:
        reporter.write_line(f'RR_STORE_URL={_OWN_STORE} (a fresh store of this run; set RR_STORE_URL to name another)')


# Derive paths from the engine executable (dist/server/engine.exe)
# so they resolve correctly whether rocketride-server is standalone or a submodule.
import sys

_ENGINE_DIR = Path(sys.executable).resolve().parent

# Load environment variables from the build output root (next to the engine).
try:
    from dotenv import load_dotenv

    load_dotenv(_ENGINE_DIR / '.env')
except ImportError:
    pass  # dotenv is optional


# The sys.modules guard: each test, and each test module's import, leaves the node packages, the libraries and
# SDKs it stands in for and the engine's own packages as it found them; numpy, depends and engLib are imported
# here, once, when the guard is built. A plugin object, registered in pytest_configure below.
# Imported package-relative on purpose: putting this directory on sys.path would let
# its node-named subpackages (text_output/, response/, telegram/, ...) shadow the real
# node packages under src/nodes (see #1687).
from . import _sys_modules_watch  # noqa: E402


# =============================================================================
# Test Configuration
# =============================================================================


class TestConfig:
    """Test configuration loaded from environment variables."""

    def __init__(self) -> None:
        """Initialize test configuration from ROCKETRIDE_* environment variables."""
        # An IP, not 'localhost': on Windows the name tries ::1 first, ~2 s per connect.
        self.uri = os.getenv('ROCKETRIDE_URI', 'http://127.0.0.1:5565')
        self.auth = os.getenv('ROCKETRIDE_APIKEY', 'MYAPIKEY')
        self.timeout = float(os.getenv('ROCKETRIDE_TEST_TIMEOUT', '30.0'))

    def as_dict(self) -> Dict[str, Any]:
        """
        Return the test configuration as a dictionary.

        Returns:
            Dictionary containing the test configuration.
        """
        return {'uri': self.uri, 'auth': self.auth, 'timeout': self.timeout}


# Global config instance
TEST_CONFIG = TestConfig()


# =============================================================================
# Server Availability
# =============================================================================


async def is_server_available() -> bool:
    """Check if test server is available."""
    try:
        from rocketride import RocketRideClient

        client = RocketRideClient(uri=TEST_CONFIG.uri, auth=TEST_CONFIG.auth)
        await client.connect()
        await client.ping()
        await client.disconnect()
        return True
    except Exception:
        return False


@pytest_asyncio.fixture(scope='session')
async def server_available():
    """Check server availability once per session."""
    available = await is_server_available()
    if not available:
        pytest.skip(
            f"Server not available at {TEST_CONFIG.uri}. Run 'builder nodes:test' to start server automatically."
        )
    return True


# =============================================================================
# Client Fixtures
# =============================================================================


@pytest_asyncio.fixture
async def client(server_available):  # noqa: ARG001 — pytest fixture dependency, not unused
    """
    Provide a connected RocketRideClient for tests.

    Usage:
        async def test_something(client):
            result = await client.use(pipeline=pipeline)
            ...
    """
    from rocketride import RocketRideClient

    _client = RocketRideClient(uri=TEST_CONFIG.uri, auth=TEST_CONFIG.auth)
    await _client.connect()

    yield _client

    if _client.is_connected():
        try:
            await asyncio.wait_for(_client.disconnect(), timeout=10.0)
        except (asyncio.TimeoutError, Exception):
            pass  # Best-effort cleanup — don't let teardown hang the suite


@pytest.fixture
def test_config():
    """Provide test configuration."""
    return TEST_CONFIG


@pytest.fixture(autouse=True)
def _reset_node_channel():
    """Start and end every test with no node channel installed.

    A node's doors (``self.state``, ``self.files``, ``self.database``, ``self.vector`` and ``self.graph``) send
    over the one channel the engine's data server installs (``rocketlib.setNodeChannel``). A test that stands in
    a channel of its own installs it the same way; none is left for the next test.
    """
    try:
        from rocketlib import setNodeChannel
    except ImportError:
        # Outside the engine environment there is no rocketlib to reset
        yield
        return

    setNodeChannel(None)
    yield
    setNodeChannel(None)


# =============================================================================
# Test Markers
# =============================================================================


def pytest_configure(config):
    """Register custom markers, resolve the hardware snapshot, enable collect-only modes."""
    # The sys.modules guard for the watched names: registered here, after the options it reads exist
    _sys_modules_watch.GUARD.register(config)
    config.addinivalue_line('markers', 'requires_server: mark test as requiring a running server')
    config.addinivalue_line('markers', 'node(name): mark test as testing a specific node')
    config.addinivalue_line(
        'markers',
        'skip_node: test for a node in skip_nodes (excluded from default run; run with -m skip_node or -k <node_name>)',
    )
    config.addinivalue_line('markers', 'requires_hardware(device, need_gb): heavy test gated by requiresHardware')
    config.addinivalue_line(
        'markers', 'hardware_unmet(reason, strict): requiresHardware invalid, or not met in strict mode'
    )

    workerinput = getattr(config, 'workerinput', None)
    if workerinput and gate.WORKER_KEY in workerinput:
        snapshot = HardwareSnapshot.from_dict(workerinput[gate.WORKER_KEY])
    else:
        try:
            gate.parse_lanes(os.environ.get(gate.ENV_LANES))
            snapshot = gate.resolve_snapshot(os.environ, TEST_CONFIG.uri)
        except ValueError as exc:
            raise pytest.UsageError(str(exc)) from exc
    config.stash[_SNAPSHOT] = snapshot

    warmup_mode = config.getoption('warmup_models', None)
    list_mode = config.getoption('list_skipped', None)
    if warmup_mode and list_mode:
        raise pytest.UsageError('--warmup-models and --list-skipped cannot be combined')
    if warmup_mode or list_mode:
        if _worker_count(config) > 1:
            raise pytest.UsageError('--warmup-models / --list-skipped run in a single process; drop -n')
        mode = _WarmupMode(config) if warmup_mode else _SkipReportMode(config)
        config.pluginmanager.register(mode, 'rocketride-collect-mode')

    only = config.getoption('only_nodes', None)
    if only is not None:
        config.stash[_NODES] = scope.node_names(_NODES_SRC_DIR)
        try:
            config.stash[_ONLY_NODES] = scope.parse_only_nodes(only, config.stash[_NODES])
        except ValueError as exc:
            raise pytest.UsageError(str(exc)) from exc


# =============================================================================
# Dynamic Node Test Framework
# =============================================================================

from ai.common.utils.hardware import HardwareSnapshot  # noqa: E402

from .framework import discover_testable_nodes, gate, scope, warmup, NodeTestConfig, NodeTestRunner  # noqa: E402
from .framework.runner import connection_group  # noqa: E402


@pytest.fixture(scope='session')
def testable_nodes() -> List[NodeTestConfig]:
    """Discover all nodes with test configurations."""
    return discover_testable_nodes()


@pytest_asyncio.fixture
async def node_test_runner(client):
    """
    Fixture to create a TestRunner for a specific node config.

    Usage:
        @pytest.mark.parametrize('node_config', [...])
        async def test_node(node_test_runner, node_config):
            runner = await node_test_runner(node_config)
            ...
    """
    runners = []

    async def _create_runner(config: NodeTestConfig, profile: str | None = None) -> NodeTestRunner:
        runner = NodeTestRunner(client, config, profile)
        await runner.setup()
        runners.append(runner)
        return runner

    yield _create_runner

    # Cleanup all runners
    for runner in runners:
        await runner.teardown()


# =============================================================================
# Gating: environment, native libraries, hardware
# =============================================================================

# Excluded from the default dynamic run (test_dynamic.py): they pull large libraries,
# use heavy models, or depend on local services, which would cause CI timeouts or OOM.
# Opt in via ROCKETRIDE_INCLUDE_SKIP:
#   ROCKETRIDE_INCLUDE_SKIP=embedding_image pytest nodes/test/test_dynamic.py -v -k embedding_image
SKIP_NODES = {
    'anonymize',
    'ocr',
    'ner',
    'embedding_image',
    # Download model weights from huggingface.co at test time, so they turn the
    # required CI check red whenever the HF hub is unreachable/rate-limited — on
    # PRs unrelated to embeddings (RR-1120). Same class as embedding_image above.
    'embedding_transformer',  # sentence-transformers (miniLM)
    'embedding_video',  # CLIP (openai-patch16)
    'image_cleanup',
    'frame_grabber',
    'audio_transcribe',  # it downloads faster-whisper model (1.5GB)
    'audio_tts',
    # Heavy vision models (model download); opt in via ROCKETRIDE_INCLUDE_SKIP.
    'depth_estimate',
    'detect',
    'detect_segment',
    'caption',
    'background_removal',
    'pose_estimation',
    'face_detection',
    # Temporarily exclude nodes with failing tests until they can be fixed and re-enabled:
    'store_elasticsearch',
    # Require live third-party API credentials (no live calls in default CI):
    'tool_xtrace_memory',
    'tool_mem0',
    # Hits data.sec.gov from the services.json test block; opt in via
    # ROCKETRIDE_INCLUDE_SKIP=authoritative_overlay.
    'authoritative_overlay',
}

_SNAPSHOT = pytest.StashKey[HardwareSnapshot]()
_PLAN = pytest.StashKey[gate.Plan]()
#: The nodes --only-nodes names (None: every node), and the node folders a test may belong to.
_ONLY_NODES = pytest.StashKey[Optional[Set[str]]]()
_NODES = pytest.StashKey[Set[str]]()
#: This folder, and the node sources discovery reads (framework.discovery's default).
_TESTS_DIR = Path(__file__).resolve().parent
_NODES_SRC_DIR = _TESTS_DIR.parent / 'src' / 'nodes'


def pytest_addoption(parser):
    """Register the collect-only modes."""
    _sys_modules_watch.GUARD.add_options(parser)
    group = parser.getgroup('rocketride', 'RocketRide node tests')
    group.addoption(
        '--warmup-models',
        nargs='?',
        const='download',
        choices=('download', 'plan'),
        default=None,
        help='Download the models of the selected heavy tests instead of running them; "plan" only lists them.',
    )
    group.addoption(
        '--list-skipped',
        nargs='?',
        const='all',
        choices=('all',) + gate.CATEGORIES,
        default=None,
        help='List the selected tests that will be skipped, grouped by reason, instead of running them.',
    )
    group.addoption(
        '--rocketride-report',
        metavar='PATH',
        default=None,
        help='Also write the --warmup-models / --list-skipped report to PATH (the builder prints it at the end).',
    )
    group.addoption(
        '--tasks-only',
        action='store_true',
        default=False,
        help='Run only the tests that reach the test server, the ones that can start a task; deselect the rest.',
    )
    group.addoption(
        '--only-nodes',
        metavar='NODE,...',
        default=None,
        help='Run only the tests of these nodes ("none": of no node) and the tests that belong to no node; '
        'deselect the rest (framework/scope.py says which node a test belongs to).',
    )


# The fixtures a test reaches the test server through: this file's ``client`` (named by the ``server_available``
# it depends on, since several test files have a ``client`` of their own that is no server client) and all built
# on it; ``rig``, the doors' and the vector tools' own connection; ``engine``, the live Discord tests' session.
_SERVER_FIXTURES = frozenset({'server_available', 'rig', 'engine'})


def _reaches_the_server(item) -> bool:
    """Whether a test can start a task: it uses a server fixture, or is marked ``requires_server``."""
    if _SERVER_FIXTURES.intersection(getattr(item, 'fixturenames', ())):
        return True
    return item.get_closest_marker('requires_server') is not None


def _needs_the_test_doors_node(item) -> bool:
    """Whether a test builds its pipeline from the ``test_doors`` node: one under ``test_doors`` with a ``rig``."""
    if 'rig' not in getattr(item, 'fixturenames', ()):
        return False
    return 'test_doors' in Path(str(item.path)).parts


def _worker_count(config) -> int:
    """Number of xdist workers in this session (1 without xdist)."""
    workerinput = getattr(config, 'workerinput', None)
    if workerinput:
        return int(workerinput.get('workercount', 1))
    if getattr(config.option, 'dist', 'no') == 'no':
        return 1
    return max(1, len(getattr(config.option, 'tx', None) or []))


def _suite_timeout(config):
    """The pytest-timeout limit in effect (CLI over ini), or None."""
    try:
        value = config.getoption('timeout', None)
        if value is None:
            value = config.getini('timeout')
        return float(value) if value not in (None, '') else None
    except (ValueError, TypeError):
        return None


def _plan(config) -> gate.Plan:
    """Gating decisions for every dynamic test parameter, computed once per process."""
    if _PLAN not in config.stash:
        snapshot = config.stash[_SNAPSHOT]
        strict = gate.truthy(os.environ.get(gate.ENV_STRICT))
        include_skip = {n.strip() for n in os.environ.get('ROCKETRIDE_INCLUDE_SKIP', '').split(',') if n.strip()}
        specs = gate.build_specs(discover_testable_nodes(), 'test', snapshot, strict, SKIP_NODES, include_skip)
        # fulltest runs explicitly (nodes:test-full), so no skip_nodes filter.
        specs += gate.build_specs(discover_testable_nodes(test_key='fulltest'), 'fulltest', snapshot, strict)
        lanes, count = gate.assign_lanes(
            specs, snapshot, _worker_count(config), gate.parse_lanes(os.environ.get(gate.ENV_LANES))
        )
        config.stash[_PLAN] = gate.Plan(snapshot, strict, specs, lanes, count)
    return config.stash[_PLAN]


def _params(config, test_key: str):
    """pytest.param entries for one test key.

    Marks are applied here, not in `pytest_collection_modifyitems`, because xdist
    reads `xdist_group` during its own collection pass. Heavy tests share lanes
    (`hwN` groups) so that, under `--dist loadgroup`, each lane runs serially.
    The tests of a node that takes a connection share one group per connection
    type (`connection_group`), so two never add one name at once; a heavy one
    keeps its lane.
    """
    plan = _plan(config)
    suite_timeout = _suite_timeout(config)
    params = []
    for spec in plan.for_key(test_key):
        marks = []
        if spec.skip:
            marks.append(pytest.mark.skip(reason=spec.skip))
        if spec.fail:
            marks.append(pytest.mark.hardware_unmet(reason=spec.fail, strict=spec.fail_strict))
        group = connection_group(spec.config)
        if spec.heavy:
            marks.append(pytest.mark.xdist_group(f'hw{plan.lanes.get(spec.key, 0)}'))
            if spec.runnable:
                marks.append(pytest.mark.requires_hardware(device=spec.device, need_gb=spec.need_gb))
        elif group:
            marks.append(pytest.mark.xdist_group(group))
        # Group timeouts only extend the suite limit; they never shorten it.
        if suite_timeout and spec.timeout and spec.timeout > suite_timeout:
            marks.append(pytest.mark.timeout(spec.timeout))
        params.append(pytest.param((spec.config, spec.profile), id=spec.id, marks=marks))
    return params


def pytest_generate_tests(metafunc):
    """Parametrize the dynamic tests from the 'test' and 'fulltest' keys of service*.json."""
    if 'node_test_config' in metafunc.fixturenames:
        metafunc.parametrize('node_test_config', _params(metafunc.config, 'test'))
    if 'node_fulltest_config' in metafunc.fixturenames:
        metafunc.parametrize('node_fulltest_config', _params(metafunc.config, 'fulltest'))


@pytest.hookimpl(optionalhook=True)
def pytest_configure_node(node):
    """Hand the controller's hardware snapshot to each xdist worker."""
    node.workerinput[gate.WORKER_KEY] = node.config.stash[_SNAPSHOT].to_dict()


@pytest.hookimpl(optionalhook=True)
def pytest_xdist_node_collection_finished(node, ids):
    """Abort before any test runs when heavy tests would run side by side."""
    config = node.config
    dist = config.getoption('dist', 'no')
    workers = _worker_count(config)
    if dist == 'loadgroup' or workers <= 1:
        return
    hits = gate.heavy_nodeids(ids, _plan(config).runnable_heavy_keys())
    if hits:
        pytest.exit(
            f'{len(hits)} heavy test(s) selected (e.g. {hits[0]}) with {workers} xdist workers and '
            f'--dist {dist}; heavy tests need --dist loadgroup to run in their lanes.',
            returncode=pytest.ExitCode.USAGE_ERROR,
        )


def pytest_report_header(config):
    """Show what the hardware gate sees, and whether the GPU is busy."""
    bits = [f'strict {"on" if gate.truthy(os.environ.get(gate.ENV_STRICT)) else "off"}']
    if _worker_count(config) > 1:
        lanes = os.environ.get(gate.ENV_LANES) or '1'
        bits.append(f'{_plan(config).lane_count} heavy lane(s) ({gate.ENV_LANES}={lanes})')
    lines = [f'hardware: {config.stash[_SNAPSHOT].describe()}; {", ".join(bits)}']
    busy = _plan(config).busy_gpu_note()
    if busy:
        lines.append(f'hardware: {busy}')
    return lines


def pytest_runtest_setup(item):
    """Fail strict-mode hardware misses; wait for a heavy CUDA test's VRAM to be free."""
    unmet = item.get_closest_marker('hardware_unmet')
    if unmet:
        reason = unmet.kwargs['reason']
        if unmet.kwargs.get('strict'):
            reason += f' (strict mode: {gate.ENV_STRICT} is set)'
        pytest.fail(reason, pytrace=False)

    hw = item.get_closest_marker('requires_hardware')
    if not hw or hw.kwargs.get('device') != 'cuda' or not hw.kwargs.get('need_gb'):
        return
    if item.config.stash[_SNAPSHOT].source != 'probe':
        return
    need = hw.kwargs['need_gb']
    ok, mem = gate.wait_for_free_vram(need)
    if not ok and (mem is None or mem.free_gb is None):
        pytest.fail(
            f'[hardware] needs {need:g} GB free VRAM, but the GPU reported none for '
            f'{gate.PREFLIGHT_WAIT_S:.0f}s: NVML stopped answering since the session started.',
            pytrace=False,
        )
    if not ok:
        held = f' (held by: {", ".join(mem.residents)})' if mem.residents else ''
        pytest.fail(
            f'[hardware] needs {need:g} GB free VRAM but only {mem.free_gb:.1f} GB of {mem.total_gb:.1f} GB '
            f'is free after {gate.PREFLIGHT_WAIT_S:.0f}s{held}. An earlier test kept its memory, or another '
            f'process is using the GPU.',
            pytrace=False,
        )


# =============================================================================
# Collect-only modes: --warmup-models, --list-skipped
# =============================================================================


def _static_skip_reason(item):
    """Reason a skip/skipif mark would skip ``item`` with, or None."""
    try:
        from _pytest.skipping import evaluate_skip_marks
    except ImportError:
        mark = item.get_closest_marker('skip')
        if mark is None:
            return None
        return mark.kwargs.get('reason') or (mark.args[0] if mark.args else 'unconditional skip')
    try:
        skipped = evaluate_skip_marks(item)
    except Exception:
        return None
    return skipped.reason if skipped else None


class _CollectMode:
    """Plugin base: collect, act on the selected items, run none of them.

    Registered from `pytest_configure` as a separate plugin object so its hooks
    don't clash with the conftest's own (e.g. the sys.modules guard's).
    """

    title = ''

    def __init__(self, config):
        """Remember the config; report lines accumulate in `lines`."""
        self.config = config
        self.lines: List[str] = []

    def handle(self, items) -> None:
        """Act on the selected items (subclass hook)."""
        raise NotImplementedError

    @pytest.hookimpl(trylast=True)
    def pytest_collection_modifyitems(self, session, config, items):
        """Hand the final selection (after -k/-m) to `handle`, then deselect everything."""
        selected = list(items)
        self.handle(selected)
        config.hook.pytest_deselected(items=selected)
        items[:] = []

    def pytest_sessionfinish(self, session, exitstatus):
        """Report success (running no tests is the point) and write the report file, if asked."""
        if exitstatus == pytest.ExitCode.NO_TESTS_COLLECTED:
            session.exitstatus = pytest.ExitCode.OK
        report = self.config.getoption('rocketride_report', None)
        if report and self.lines:
            heading = self.title[:1].upper() + self.title[1:]
            Path(report).write_text('\n'.join([heading, *self.lines]) + '\n', encoding='utf-8')

    def pytest_terminal_summary(self, terminalreporter):
        """Print the accumulated report as its own section."""
        if self.lines:
            terminalreporter.section(self.title)
            for line in self.lines:
                terminalreporter.write_line(line)


class _SkipReportMode(_CollectMode):
    """--list-skipped: report the selected tests that will be skipped, by reason."""

    title = 'tests that will be skipped'

    def __init__(self, config):
        """Also track module-level skips, which never become items."""
        super().__init__(config)
        self.collect_skips = []

    def pytest_collectreport(self, report):
        """Record a module skipped at collection (``pytest.skip(allow_module_level=True)``).

        With ``--only-nodes``, only a module of a named node or of no node: the others' tests are not selected.
        """
        if not _module_selected(self.config, report.nodeid):
            return
        if report.skipped and isinstance(report.longrepr, tuple):
            category, text = gate.split_reason(str(report.longrepr[2]))
            self.collect_skips.append((report.nodeid, category, text, None))

    def handle(self, items) -> None:
        """Categorise each item's skip (or strict-mode failure) reason."""
        entries = list(self.collect_skips)
        for item in items:
            unmet = item.get_closest_marker('hardware_unmet')
            reason = unmet.kwargs['reason'] if unmet else _static_skip_reason(item)
            if reason is not None:
                category, text = gate.split_reason(reason)
                note = None
                if unmet:
                    note = 'fails in strict mode' if unmet.kwargs.get('strict') else 'fails: invalid declaration'
                entries.append((item.nodeid, category, text, note))
        only = self.config.getoption('list_skipped')
        selected = len(items) + len(self.collect_skips)
        self.lines = gate.format_skip_report(entries, selected, _plan(self.config), only)


class _WarmupMode(_CollectMode):
    """--warmup-models: fetch (or, with =plan, list) the models of the selected heavy tests."""

    title = 'model warmup'

    def handle(self, items) -> None:
        """Resolve the runnable heavy items to snapshots and fetch what is missing.

        A failed download is reported, not fatal: the affected test fails on its
        own with the real error.
        """
        pairs = []
        for item in items:
            callspec = getattr(item, 'callspec', None)
            if callspec is None or not item.get_closest_marker('requires_hardware'):
                continue
            pair = callspec.params.get('node_test_config') or callspec.params.get('node_fulltest_config')
            if pair:
                pairs.append(pair)
        refs = warmup.collect_refs(pairs)
        download = self.config.getoption('warmup_models') == 'download'
        tr = self.config.pluginmanager.get_plugin('terminalreporter')
        capman = self.config.pluginmanager.get_plugin('capturemanager')
        write = tr.write_line if tr else print

        pending = not_ready = 0
        for ref in refs:
            status = warmup.inspect(ref)
            line = warmup.describe(status)
            error = status.error
            if download and status.missing and not error:
                write(f'warmup: downloading {line}')
                with capman.global_and_fixture_disabled() if capman else contextlib.nullcontext():
                    error = warmup.download(status)
                line = f'{ref.label}: download failed ({error})' if error else f'{ref.label}: downloaded'
            elif not error:
                pending += status.missing_bytes
            not_ready += bool(error)
            self.lines.append(line)

        summary = f'{len(refs)} model(s) for {len(pairs)} selected heavy test(s)'
        if not download:
            summary += f'; {warmup.format_size(pending)} to download'
        self.lines.append(summary)
        if not_ready:
            self.lines.append(f'{not_ready} model(s) not ready; their tests will fail when they load them.')


def pytest_collection_modifyitems(config, items):
    """Leave the door tests out, and skip the cases of nodes that work on the server's files, when nodes:test runs its
    tasks in containers or pods.

    Every door test under ``test_doors`` runs through a ``rig`` fixture, which builds its pipeline from the
    ``test_doors`` node (a ``rig`` elsewhere, the vector tools' one, builds from nodes the image holds). A test
    node (a folder named ``test_*``) is left out of the node image, so a task in a container answers "The service
    test_doors was not found". They are deselected, not skipped: no such test can run there, so the run's counts
    are of tests a container can run. The doors themselves work there: they go over the task's connection to the
    engine. A node with the ``filesystem`` capability (local_text_output) is refused before such a task starts.

    With ``--only-nodes``, first deselect the tests of every other node (``_deselect_other_nodes``).

    With ``--tasks-only``, then deselect every test that does not reach the test server: where the tasks run
    cannot change the result of a test that starts none (container:test, after nodes:test ran them all).
    """
    _deselect_other_nodes(config, items)
    if config.getoption('tasks_only', False):
        dropped = [item for item in items if not _reaches_the_server(item)]
        if dropped:
            items[:] = [item for item in items if _reaches_the_server(item)]
            config.hook.pytest_deselected(items=dropped)

    runtime = os.environ.get('RR_TEST_TASK_RUNTIME', '')
    if runtime not in ('docker', 'k8s'):
        return
    refused = pytest.mark.skip(
        reason=f"--runtime={runtime}: a node that works on the server's files is refused in a container or a pod"
    )
    absent = [item for item in items if _needs_the_test_doors_node(item)]
    if absent:
        items[:] = [item for item in items if not _needs_the_test_doors_node(item)]
        config.hook.pytest_deselected(items=absent)
    for item in items:
        params = getattr(getattr(item, 'callspec', None), 'params', {})
        node = params.get('node_test_config') or params.get('node_fulltest_config')
        if node and 'filesystem' in node[0].capabilities:
            item.add_marker(refused)


def _node_of(item, nodes, files) -> Optional[str]:
    """The node a test belongs to (framework/scope.py), or None: its dynamic test's node, else its file's.

    ``files`` keeps each test file's node, so a file of many tests is read once.
    """
    params = getattr(getattr(item, 'callspec', None), 'params', {})
    dynamic = params.get('node_test_config') or params.get('node_fulltest_config')
    if dynamic:
        return dynamic[0].node_name
    path = str(item.path)
    if path not in files:
        files[path] = _node_of_path(path, nodes)
    return files[path]


def _node_of_path(path, nodes) -> Optional[str]:
    """The node a test file, or a node's test folder, under nodes/test belongs to (framework/scope.py), or None."""
    full = Path(path).resolve()
    try:
        parts = full.relative_to(_TESTS_DIR).parts
    except ValueError:
        parts = ()
    if len(parts) == 1 and full.is_dir():
        return parts[0] if parts[0] in nodes else None
    return scope.node_of(parts, nodes)


def _module_selected(config, nodeid) -> bool:
    """Whether ``--only-nodes`` keeps the tests of the module a collection node id names."""
    only = config.stash.get(_ONLY_NODES, None)
    if only is None:
        return True
    node = _node_of_path(Path(config.rootpath, nodeid.split('::')[0]), config.stash[_NODES])
    return node is None or node in only


def _deselect_other_nodes(config, items) -> None:
    """With ``--only-nodes``, deselect the tests that belong to a node it does not name.

    A test that belongs to no node stays: it is not about one node (the framework's own tests, the contracts, the
    checks over every node), and the CI selection that names the nodes runs it whatever changed.
    """
    only = config.stash.get(_ONLY_NODES, None)
    if only is None:
        return
    nodes = config.stash[_NODES]
    files = {}
    dropped = []
    kept = []
    for item in items:
        node = _node_of(item, nodes, files)
        (dropped if node is not None and node not in only else kept).append(item)
    if dropped:
        items[:] = kept
        config.hook.pytest_deselected(items=dropped)
