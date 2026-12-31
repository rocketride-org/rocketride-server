"""
Unit tests for ai.modules.task.task_engine.Task — pure-logic methods.

``TaskEngine.__init__`` is heavy (sockets, TASK_STATUS construction, DAP base,
asyncio locks, ...), so tests bypass it via ``__new__`` and seed only the
attributes the method under test consults. Real method objects are then
invoked through ``TaskEngine.<method>(stub, ...)`` so coverage tracks them.

Focus areas:

- ``_check_pipeline`` — source-component validation + status.name composition
- ``_build_task`` — subprocess-config shape
- ``_is_debugging`` / ``_get_attach_subprocesses`` — sys.modules probes
- ``is_task_complete`` / ``is_live`` / ``get_status`` — accessors
- ``note_activity`` / ``idle_since`` / ``idle_seconds`` / ``ages`` — the engine's own inactivity timer
- ``send_scheduled_updates`` — state setter

One method is already exercised by separate, security-focused tests:

- ``_task_file_bytes`` with the subprocess runtime's writer — see
  ``test_temp_file_security.py``

The subprocess runtime itself (argv, python shim, ``file_checksum``) is in
``test_launcher_subprocess.py``.
"""

from __future__ import annotations

import ast
import asyncio
import contextlib
import hashlib
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from rocketride import TASK_STATE

from ai.constants import CONST_STATUS_HISTORY_LIMIT
from ai.modules.task import credential_scrub
from ai.modules.task.launcher import SubprocessLauncher
from ai.modules.task.launcher.base import finish_through_cancels
from ai.modules.task.launcher.docker import DockerLauncher
from ai.modules.task.launcher.k8s import K8sLauncher
from ai.modules.task.launcher.subprocess import SubprocessLaunch
from ai.modules.task.task_engine import (
    CONST_ENGINE_ENV_REFUSALS,
    CONST_ENGINE_ENV_WARNINGS,
    CONST_HYDRADB_DEFAULT_BASE_URL,
    CONST_STARTUP_FAILURE_KEPT,
    CONST_TRACE_PAYLOAD_CAP,
    CONST_TRACE_PREVIEW_BYTES,
    SHARED_EXIT_CRASHED,
    SHARED_EXIT_NOT_INSTALLED,
    SHARED_EXIT_OUT_OF_MEMORY,
    SHARED_EXIT_START_FAILED,
    SHARED_EXIT_STOPPED,
    TaskEngine,
    abnormal_end_reason,
    cap_trace_payload,
    engine_env_violation,
    engine_env_warnings,
    filter_subprocess_env,
    merge_status_notes,
    named_by_node,
    presenting_credential,
    saas_pipeline_violation,
)
from ai.modules.task.trace_owner import TraceOwners
from ai.modules.task.types import EngineState, TaskError


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _task(*, source='src-id', task_name=None, pipeline=None, status=None):
    """
    Build a Task with __init__ bypassed.

    Tests seed only the attributes consumed by the method under test:
    ``id``, ``source``, ``_task_name``, ``_pipeline``, ``_status``,
    ``_threads``, ``_pipelineTraceLevel``, ``engine_key``, ``shared``,
    ``_holds``, ``address``.

    Args:
        source: id of the source component to look up in ``_check_pipeline``.
        task_name: optional task name used by ``_check_pipeline`` to compose
            ``status.name``.
        pipeline: pipeline dict to attach (default empty).
        status: optional TASK_STATUS-shaped stand-in; auto-built if None.

    Returns:
        Task: bare instance ready for method calls.
    """
    t = TaskEngine.__new__(TaskEngine)
    # the server hands out engine ids and records which control owns each request tree;
    # it runs no egress proxy, so a launch gets no egress block and its end and a hold's
    # release have nothing to tell it
    t._server = SimpleNamespace(
        next_engine_id=lambda: 1,
        node_id=1,
        trace_owners=TraceOwners(),
        is_stopping=lambda: False,  # the server runs on
    )
    # The default runtime, spawn: a hosted engine's launch gets a home of its own (_build_subprocess_env)
    t._launcher = SimpleNamespace(isolated=False)
    t.id = 'task-test'
    t.engine_key = 'enginehash:user-1'
    t.engine_id = 1
    # No node of its pipeline has a requirement file, as __init__ leaves an engine given none
    t.node_requirements = {}
    # Nor a published custom node
    t.nodes = {}
    # Refused output lines' reports, as __init__ starts them (the teardown cancels any due)
    t._refusal_reports = {}
    t._is_terminating = False
    t.shared = False
    # A request source's engine: it runs no work of its own
    t.self_driven = False
    # One hold, which lets the engine age: the control that started it
    t._holds = {'dev.user-1.acme.proj-test.src-id': True}
    # No first holder recorded, as __init__ leaves it: the first acquire on an engine holding nothing records it
    t._first_holder = ''
    # No binding open yet, as __init__ leaves it (a release ends the released control's bindings)
    t._bindings = {}
    t.dormant_reason = None
    t.state = EngineState.STARTING
    t.address = 'acme.proj-test.src-id'
    t._data_token = 'dt_test'
    t.client_id = 'user-1'
    t.team_id = 'team-1'
    t.org_id = 'org-1'
    t.source = source
    # Real tasks always carry their project id; _forward_task_event stamps
    # it into every forwarded body (identity safety net).
    t.project_id = 'proj-test'
    t._task_name = task_name
    t._pipeline = pipeline if pipeline is not None else {}
    t._threads = 4
    t._pipelineTraceLevel = None
    t._run_kind = 'dev'
    t._owner_kind = 'user'
    # Started by a request, not on the deploy rail, as an interactive run's engine is
    t._run_trigger = ''
    t._status = status if status is not None else SimpleNamespace(name='', state=0, exitMessage='')
    t._control_notes = {}
    t._last_activity = 0.0
    t._last_pipeline_event = 0.0
    # No profile session open on it, as __init__ leaves it
    t.profiling = None
    t._status_updated = False
    t.info = {}
    # No metrics until a start sets them up, and no shares kept from a run, as __init__ leaves it
    t._task_metrics = None
    t._final_control_tokens = {}
    t._final_control_advisory = {}
    # Run-log continuum state consulted by _forward_task_event's stamping
    # safety net (see TaskEngine.stamp_log_event): fresh-stream counter + no writer.
    t._log_seq_next = 1
    t._run_logs = {}
    t._run_log_streams = {}
    t._run_logs_left = {}
    t._run_logs_borrowed = {}
    t._run_logs_left_borrowed = {}
    t._run_log_open_lock = asyncio.Lock()
    t._run_logs_ending = False
    t._run_log_failed = set()
    # debug_message is normally inherited from DAPBase and requires
    # _call_debug_message to be wired by __init__. Bypass with a MagicMock.
    t.debug_message = MagicMock()
    # Channel state __init__ would have set
    TaskEngine._reset_channel_state(t)
    return t


@pytest.fixture(autouse=True)
def _launch_homes_in_tmp_path(monkeypatch, tmp_path):
    """
    A hosted or shared-host environment built here makes its launch home under the test's own folder.

    Most tests build the environment without ending the launch, so the home is never removed by an end;
    under ``tmp_path`` it goes with the test's folder instead of staying in the system temp folder. Nor does
    such a build make the NLTK_DATA folder it defaults to under the real home of whoever runs the tests
    (``task_home.model_cache_env``); test_task_home.py covers that folder under a home of its own.
    """
    import ai.modules.task.task_home as task_home

    root = tmp_path / 'launch-homes'
    root.mkdir()
    monkeypatch.setattr(task_home, 'task_home_root', lambda: str(root))
    monkeypatch.setattr(task_home, '_make_cache_folder', lambda path: None)
    return root


async def _reach_or_join(reached: asyncio.Event, call: asyncio.Future) -> None:
    """
    Wait for a held start's checkpoint; when it is not reached, join ``call`` before the test fails.

    A call that raised before the checkpoint fails the test with its own error, not a timeout, and a call that
    stalled before it is cancelled and joined, so none is left pending.

    Args:
        reached: Set when the start reaches its checkpoint.
        call: The task making the start.

    Raises:
        Exception: What ``call`` raised before the checkpoint.
        pytest.fail.Exception: The checkpoint was not reached within five seconds.
    """
    # Step 1: the checkpoint, or the call ending first, within the deadline; the checkpoint's wait never outlives it
    checkpoint = asyncio.ensure_future(reached.wait())
    try:
        await asyncio.wait({checkpoint, call}, timeout=5, return_when=asyncio.FIRST_COMPLETED)
    finally:
        checkpoint.cancel()
    if reached.is_set():
        return

    # Step 2: never reached: a call still running is cancelled, and the call is joined either way
    call.cancel()
    (outcome,) = await asyncio.gather(call, return_exceptions=True)

    # Step 3: the call's own failure says why; otherwise it stalled before the checkpoint
    if isinstance(outcome, Exception):
        raise outcome
    pytest.fail('the start never reached its checkpoint')


# ---------------------------------------------------------------------------
# _check_pipeline
# ---------------------------------------------------------------------------


def test_check_pipeline_raises_when_source_missing():
    """A pipeline whose ``source`` id is absent from components raises ValueError."""
    t = _task(source='not-there')
    pipeline = {'schema': 2, 'components': [{'id': 'other', 'config': {}}]}
    with pytest.raises(ValueError, match='source component "not-there"'):
        TaskEngine._check_pipeline(t, pipeline)


def test_check_pipeline_creates_config_dict_if_missing():
    """A source component without ``config`` gets an empty dict inserted."""
    t = _task(source='src')
    component = {'id': 'src'}
    pipeline = {'schema': 2, 'components': [component]}
    TaskEngine._check_pipeline(t, pipeline)
    assert component['config'] == {'mode': 'Source', 'type': 'Unknown'}


def test_check_pipeline_fills_mode_and_type_defaults():
    """Missing mode defaults to 'Source'; missing type defaults to the component's provider."""
    t = _task(source='src')
    component = {'id': 'src', 'provider': 'rocketride.kafka', 'config': {}}
    TaskEngine._check_pipeline(t, {'schema': 2, 'components': [component]})
    assert component['config']['mode'] == 'Source'
    assert component['config']['type'] == 'rocketride.kafka'


def test_check_pipeline_preserves_existing_mode_and_type():
    """When mode/type are already set, they are not overwritten."""
    t = _task(source='src')
    component = {
        'id': 'src',
        'provider': 'rocketride.kafka',
        'config': {'mode': 'Custom', 'type': 'overridden'},
    }
    TaskEngine._check_pipeline(t, {'schema': 2, 'components': [component]})
    assert component['config']['mode'] == 'Custom'
    assert component['config']['type'] == 'overridden'


def test_check_pipeline_composes_status_name_from_task_name():
    """status.name = f'{task_name}.{component_name | source_id}'."""
    t = _task(source='src', task_name='daily-ingest')
    component = {'id': 'src', 'name': 'reader'}
    TaskEngine._check_pipeline(t, {'schema': 2, 'components': [component]})
    assert t._status.name == 'daily-ingest.reader'


def test_check_pipeline_falls_back_to_task_id_and_source_id():
    """When neither task_name nor component.name are set, ids are used."""
    t = _task(source='src')
    TaskEngine._check_pipeline(t, {'schema': 2, 'components': [{'id': 'src'}]})
    assert t._status.name == 'task-test.src'


def test_check_pipeline_uses_config_name_when_component_name_missing():
    """If the component has no top-level name, fall back to config.name."""
    t = _task(source='src')
    component = {'id': 'src', 'config': {'name': 'from-config'}}
    TaskEngine._check_pipeline(t, {'schema': 2, 'components': [component]})
    assert t._status.name == 'task-test.from-config'


# ---------------------------------------------------------------------------
# _build_task
# ---------------------------------------------------------------------------


def test_build_task_returns_subprocess_config_shape(tmp_path, monkeypatch):
    """The returned dict matches the contract the engine subprocess expects."""
    monkeypatch.setattr(sys, 'executable', str(tmp_path / 'bin' / 'engine.exe'))

    pipeline = {
        'schema': 2,
        'version': 2,
        'source': 'src',
        'project_id': 'proj-1',
        'name': 'my-pipeline',
        'description': 'desc',
        'components': [{'id': 'src'}],
    }
    t = _task(pipeline=pipeline)

    config = TaskEngine._build_task(t, pipeline)

    assert config['type'] == 'pipeline'
    # The task file names the ENGINE, never a control (plan 7.2)
    assert config['taskId'] == 'enginehash:user-1'
    assert config['config']['threadCount'] == 4
    assert config['config']['pipelineTraceLevel'] is None
    # The SHAPE of the spec (C.22): the components with empty configs, the parameters map beside them
    assert config['config']['pipeline'] == {
        'schema': 2,
        'version': 2,
        'source': 'src',
        'project_id': 'proj-1',
        'name': 'my-pipeline',
        'description': 'desc',
        'components': [{'id': 'src', 'config': {}}],
        'parameters': {},
    }
    assert config['config']['keystore'] == 'kvsfile://data/keystore.json'
    # No identity and no storage anchor ride the task file: a node's state and
    # files are stamped by the server per binding (plan 5.7)
    assert 'identity' not in config and 'storage' not in config
    # The channel token stays with the engine; nothing of it is in the task file.
    assert 'dt_test' not in json.dumps(config)


def test_build_task_supplies_pipeline_version_default(monkeypatch, tmp_path):
    """An absent ``version`` field defaults to 1."""
    monkeypatch.setattr(sys, 'executable', str(tmp_path / 'engine.exe'))

    pipeline = {'schema': 2, 'source': 'src', 'components': []}
    t = _task(pipeline=pipeline)
    config = TaskEngine._build_task(t, pipeline)
    assert config['config']['pipeline']['version'] == 1


def test_the_task_file_carries_its_nodes_requirement_files_by_folder_unchanged():
    """A top-level ``nodeRequirements``: {node folder: {path: text}}, each text as the server read it."""
    pipeline = {'schema': 2, 'source': 'src', 'components': [{'id': 'src', 'provider': 'rocketride.chroma'}]}
    t = _task(pipeline=pipeline)
    # Line ends, a character outside ASCII and a nested path: nothing is rewritten on the way
    requirements = {
        'store_chroma': {'requirements.txt': 'chromadb>=0.5\r\nhttpx  # café\r\n', 'gpu/overrides.txt': 'numpy<2\n'},
        'acme__echo': {'requirements-extra.txt': 'requests\n'},
    }
    t.node_requirements = requirements

    task = TaskEngine._build_task(t, pipeline)
    written = json.loads(TaskEngine._task_file_bytes(t, pipeline, '/data').decode('utf-8'))

    assert task['nodeRequirements'] == requirements
    assert written['nodeRequirements'] == requirements
    # Beside the other top-level members, never inside the engine's config or the pipeline
    assert 'nodeRequirements' not in written['config'] and 'nodeRequirements' not in written['config']['pipeline']
    # The task's copy: writing it changes nothing the engine keeps for its next launch
    task['nodeRequirements']['store_chroma']['requirements.txt'] = 'changed'
    assert t.node_requirements['store_chroma']['requirements.txt'] == 'chromadb>=0.5\r\nhttpx  # café\r\n'


def test_a_task_file_whose_nodes_have_no_requirement_file_has_no_such_member():
    pipeline = {'schema': 2, 'source': 'src', 'components': [{'id': 'src', 'provider': 'rocketride.chroma'}]}
    t = _task(pipeline=pipeline)
    t.node_requirements = {}

    assert 'nodeRequirements' not in TaskEngine._build_task(t, pipeline)
    assert b'nodeRequirements' not in TaskEngine._task_file_bytes(t, pipeline, '/data')


# ---------------------------------------------------------------------------
# _is_debugging / _get_attach_subprocesses
# ---------------------------------------------------------------------------


def test_is_debugging_false_when_pydevd_absent(monkeypatch):
    """Without `pydevd` loaded, _is_debugging returns False."""
    monkeypatch.delitem(sys.modules, 'pydevd', raising=False)
    monkeypatch.delitem(sys.modules, 'debugpy', raising=False)
    assert TaskEngine._is_debugging(_task()) is False


def test_is_debugging_false_when_only_pydevd_loaded(monkeypatch):
    """Loading pydevd alone is not enough — debugpy must also be present."""
    monkeypatch.setitem(sys.modules, 'pydevd', MagicMock())
    monkeypatch.delitem(sys.modules, 'debugpy', raising=False)
    assert TaskEngine._is_debugging(_task()) is False


def test_is_debugging_true_when_both_present(monkeypatch):
    """When both modules are loaded, _is_debugging returns True."""
    monkeypatch.setitem(sys.modules, 'pydevd', MagicMock())
    monkeypatch.setitem(sys.modules, 'debugpy', MagicMock())
    assert TaskEngine._is_debugging(_task()) is True


def test_get_attach_subprocesses_false_when_not_debugging(monkeypatch):
    """If not running under a debugger, subprocess-attach is always False."""
    monkeypatch.delitem(sys.modules, 'pydevd', raising=False)
    assert TaskEngine._get_attach_subprocesses(_task()) is False


def test_get_attach_subprocesses_false_when_setup_missing(monkeypatch):
    """A pydevd module without SetupHolder.setup falls through to False."""
    monkeypatch.setitem(sys.modules, 'pydevd', MagicMock(spec=[]))
    monkeypatch.setitem(sys.modules, 'debugpy', MagicMock())
    assert TaskEngine._get_attach_subprocesses(_task()) is False


def test_get_attach_subprocesses_reads_multiprocess_flag(monkeypatch):
    """When pydevd.SetupHolder.setup['multiprocess'] is set, return its value."""
    pydevd = MagicMock()
    pydevd.SetupHolder = SimpleNamespace(setup={'multiprocess': True})
    monkeypatch.setitem(sys.modules, 'pydevd', pydevd)
    monkeypatch.setitem(sys.modules, 'debugpy', MagicMock())
    assert TaskEngine._get_attach_subprocesses(_task()) is True


def test_get_attach_subprocesses_swallows_unexpected_errors(monkeypatch):
    """Any exception while probing pydevd is caught and yields False."""
    pydevd = MagicMock()
    # Reading SetupHolder raises:
    type(pydevd).SetupHolder = property(lambda self: (_ for _ in ()).throw(RuntimeError('oops')))
    monkeypatch.setitem(sys.modules, 'pydevd', pydevd)
    monkeypatch.setitem(sys.modules, 'debugpy', MagicMock())
    assert TaskEngine._get_attach_subprocesses(_task()) is False


# ---------------------------------------------------------------------------
# State accessors
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    'state, complete, live',
    [
        (EngineState.NEW, False, False),
        (EngineState.STARTING, False, True),
        (EngineState.RUNNING, False, True),
        (EngineState.STOPPING, False, False),
        (EngineState.STOPPED, True, False),
        (EngineState.FAILED, True, False),
    ],
)
def test_is_task_complete(state, complete, live):
    """STOPPED and FAILED are terminal; STARTING and RUNNING are live; STOPPING is neither."""
    t = _task()
    t.state = state
    assert TaskEngine.is_task_complete(t) is complete
    assert TaskEngine.is_live.fget(t) is live


def test_get_status_returns_the_status_object():
    """get_status returns the same TASK_STATUS instance that was attached."""
    status = SimpleNamespace(state=3)
    t = _task(status=status)
    assert TaskEngine.get_status(t) is status


def test_note_activity_only_moves_the_clock_forward():
    """Activity through a hold dates the engine's idle time; an older stamp never rewinds it."""
    t = _task()
    TaskEngine.note_activity(t, 100.0)
    TaskEngine.note_activity(t, 40.0)
    assert t._last_activity == 100.0


def test_a_held_engine_ages_on_its_own_timer():
    """A hold does not keep the engine running: it ages from its last activity like any engine."""
    t = _task()
    t._last_activity = 10.0
    assert TaskEngine.idle_seconds(t, 10_000.0) == 9990.0


def test_a_ttl_zero_holder_keeps_the_engine_from_aging():
    """An engine ages only while every hold ages; a ttl-0 holder (a listener) pins it."""
    t = _task()
    t._holds = {}
    assert TaskEngine.ages.fget(t) is True
    TaskEngine.acquire(t, 'dev.user-1.acme.proj-test.src-id', 900, True)
    assert TaskEngine.ages.fget(t) is True
    TaskEngine.acquire(t, 'dev.user-2.acme.proj-test.src-id', 0, True)
    assert TaskEngine.ages.fget(t) is False


def test_a_deploy_rail_hold_keeps_the_engine_from_aging_whatever_its_ttl():
    """A hold recorded as not ageing (a schedule, a run-now) pins the engine though its ttl is a window."""
    t = _task()
    t._holds = {}
    TaskEngine.acquire(t, '=control/' + 'a' * 32, 3600, False)
    assert t._holds == {'=control/' + 'a' * 32: False} and TaskEngine.ages.fget(t) is False

    # Its release lets the engine age again
    TaskEngine.release(t, '=control/' + 'a' * 32)
    assert TaskEngine.ages.fget(t) is True


def test_a_hold_kept_only_to_finish_requests_ages_whatever_its_ttl():
    """A ttl-0 control's hold left on an engine its spec moved off no longer pins it; a control holding nothing gets no hold."""
    # A ttl-0 hold pins the engine
    t = _task()
    t._holds = {}
    TaskEngine.acquire(t, '=control/' + 'b' * 32, 0, True)
    assert TaskEngine.ages.fget(t) is False

    # Kept only to finish its requests there, it ages
    TaskEngine.age_hold(t, '=control/' + 'b' * 32)
    assert t._holds == {'=control/' + 'b' * 32: True} and TaskEngine.ages.fget(t) is True

    # A control that holds nothing here is not given a hold
    TaskEngine.age_hold(t, '=control/' + 'c' * 32)
    assert set(t._holds) == {'=control/' + 'b' * 32}


def test_an_unheld_engine_ages_from_its_last_activity_or_pipeline_event():
    """The engine is idle since the later of its last activity and last dev pipeline event."""
    t = _task()
    t._holds = {}
    t._last_activity = 100.0
    t._last_pipeline_event = 160.0
    assert TaskEngine.idle_seconds(t, 400.0) == 240.0


def test_send_scheduled_updates_flips_the_flag():
    """send_scheduled_updates marks status as needing a broadcast."""
    t = _task()
    assert t._status_updated is False
    TaskEngine.send_scheduled_updates(t)
    assert t._status_updated is True


def test_on_metrics_updated_flips_status_updated_flag():
    """_on_metrics_updated flips ``_status_updated`` to True."""
    t = _task()
    assert t._status_updated is False
    TaskEngine._on_metrics_updated(t)
    assert t._status_updated is True


# ---------------------------------------------------------------------------
# _update_status — dispatch over event types
# ---------------------------------------------------------------------------


def _make_status_for_update():
    """Build a status namespace with the attributes _update_status touches."""
    return SimpleNamespace(
        name='',
        state=0,
        exitMessage='',
        status='',
        notes=[],
        currentObject=None,
        currentSize=0,
        totalSize=0,
        totalCount=0,
        completedSize=0,
        completedCount=0,
        failedSize=0,
        failedCount=0,
        wordsSize=0,
        wordsCount=0,
        rateSize=0,
        rateCount=0,
        errors=[],
        warnings=[],
        metrics={},
    )


def test_update_status_object_event_sets_current_object_and_size():
    """An ``apaevt_status_object`` event sets ``currentObject`` and ``currentSize``."""
    t = _task(status=_make_status_for_update())
    TaskEngine._update_status(
        t,
        {
            'event': 'apaevt_status_object',
            'body': {'object': 'file.txt', 'size': 1024},
        },
    )
    assert t._status.currentObject == 'file.txt'
    assert t._status.currentSize == 1024


def test_update_status_counts_event_populates_every_counter():
    """An ``apaevt_status_counts`` event writes every counter field on the status."""
    t = _task(status=_make_status_for_update())
    TaskEngine._update_status(
        t,
        {
            'event': 'apaevt_status_counts',
            'body': {
                'totalSize': 1,
                'totalCount': 2,
                'completedSize': 3,
                'completedCount': 4,
                'failedSize': 5,
                'failedCount': 6,
                'wordsSize': 7,
                'wordsCount': 8,
                'rateSize': 9,
                'rateCount': 10,
            },
        },
    )
    assert t._status.totalSize == 1
    assert t._status.totalCount == 2
    assert t._status.completedSize == 3
    assert t._status.completedCount == 4
    assert t._status.failedSize == 5
    assert t._status.failedCount == 6
    assert t._status.wordsSize == 7
    assert t._status.wordsCount == 8
    # Rates are never copied: the status body is counts and bytes only (plan 7.5)
    assert t._status.rateSize == 0
    assert t._status.rateCount == 0


def test_update_status_error_event_appends_to_errors():
    """An ``apaevt_status_error`` event appends to ``status.errors``."""
    t = _task(status=_make_status_for_update())
    TaskEngine._update_status(
        t,
        {
            'event': 'apaevt_status_error',
            'body': {'message': 'disk full'},
        },
    )
    assert t._status.errors == ['disk full']


def test_update_status_errors_buffer_trims_to_limit():
    """Error buffer keeps only the most recent CONST_STATUS_HISTORY_LIMIT entries."""
    t = _task(status=_make_status_for_update())
    t._status.errors = [f'err-{i}' for i in range(CONST_STATUS_HISTORY_LIMIT)]
    TaskEngine._update_status(
        t,
        {
            'event': 'apaevt_status_error',
            'body': {'message': 'err-new'},
        },
    )
    assert len(t._status.errors) == CONST_STATUS_HISTORY_LIMIT
    assert t._status.errors[-1] == 'err-new'
    assert 'err-0' not in t._status.errors  # oldest evicted


def test_update_status_warning_event_appends_to_warnings():
    """An ``apaevt_status_warning`` event appends to ``status.warnings``."""
    t = _task(status=_make_status_for_update())
    TaskEngine._update_status(
        t,
        {
            'event': 'apaevt_status_warning',
            'body': {'message': 'memory pressure'},
        },
    )
    assert t._status.warnings == ['memory pressure']


def test_update_status_warnings_buffer_trims_to_limit():
    """Warning buffer keeps only the most recent CONST_STATUS_HISTORY_LIMIT entries."""
    t = _task(status=_make_status_for_update())
    t._status.warnings = [f'warn-{i}' for i in range(CONST_STATUS_HISTORY_LIMIT)]
    TaskEngine._update_status(
        t,
        {
            'event': 'apaevt_status_warning',
            'body': {'message': 'warn-new'},
        },
    )
    assert len(t._status.warnings) == CONST_STATUS_HISTORY_LIMIT
    assert t._status.warnings[-1] == 'warn-new'
    assert 'warn-0' not in t._status.warnings  # oldest evicted


@pytest.mark.parametrize(
    'event,read',
    [
        ('apaevt_status_error', lambda status: status.errors[-1]),
        ('apaevt_status_warning', lambda status: status.warnings[-1]),
        ('apaevt_status_message', lambda status: status.status),
    ],
)
def test_update_status_keeps_a_traceback_whole_and_cuts_a_long_message_with_a_marker(event, read):
    """A message kept on the status is bounded: a normal traceback whole, a long one cut with what was cut."""
    t = _task(status=_make_status_for_update())

    # A normal traceback (a few KB) is kept exactly as it came
    traceback = 'Traceback (most recent call last):\n' + '  File "node.py", line 1, in run\n    go()\n' * 80
    traceback += 'ValueError: the bad thing'
    assert 3_000 < len(traceback) < 6_000
    TaskEngine._update_status(t, {'event': event, 'body': {'message': traceback}})
    assert read(t._status) == traceback

    # A huge message keeps its beginning and its end, and says how much of it was cut between them
    huge = 'HEAD' + 'x' * 200_000 + 'TAIL'
    TaskEngine._update_status(t, {'event': event, 'body': {'message': huge}})
    kept = read(t._status)
    assert len(kept) <= 16 * 1024
    assert kept.startswith('HEAD') and kept.endswith('TAIL')
    marker = re.search(r'\n?\[\.\.\. (\d+) characters cut \.\.\.\]\n?', kept)
    assert marker is not None
    assert marker.start() + (len(kept) - marker.end()) + int(marker.group(1)) == len(huge)


def test_update_status_download_event_sets_status_string():
    """An ``apaevt_status_download`` event sets a human-readable status string."""
    t = _task(status=_make_status_for_update())
    TaskEngine._update_status(
        t,
        {
            'event': 'apaevt_status_download',
            'body': {'info': {'name': 'whisper-tiny'}},
        },
    )
    assert 'Downloading' in t._status.status
    assert 'whisper-tiny' in t._status.status


def test_update_status_message_event_sets_status_field():
    """An ``apaevt_status_message`` event copies the message into ``status.status``."""
    t = _task(status=_make_status_for_update())
    TaskEngine._update_status(
        t,
        {
            'event': 'apaevt_status_message',
            'body': {'message': 'processing 50%'},
        },
    )
    assert t._status.status == 'processing 50%'


def test_update_status_user_event_with_empty_notes_clears_notes():
    """An ``apaevt_status_user`` event with empty notes resets ``status.notes``."""
    t = _task(status=_make_status_for_update())
    t._status.notes = ['old note']
    TaskEngine._update_status(
        t,
        {
            'event': 'apaevt_status_user',
            'body': {'notes': []},
        },
    )
    assert t._status.notes == []


def test_update_status_user_event_stores_notes_as_emitted():
    """Notes keep their identity placeholders ({token}, {address}, {project_id},
    {source}) in the ENGINE's status: one engine may serve several controls, and
    TaskControl.project_status expands them per holder (plan 7.5). Strings,
    dicts and other types ride through unchanged.
    """
    t = _task(status=_make_status_for_update())
    t.address = 'acme.proj-x.src-x'
    notes = ['send to {token}', {'url-link': '{host}/webhook/{address}', 'address': '{address}', 'count': 42}, 42]
    TaskEngine._update_status(
        t,
        {
            'event': 'apaevt_status_user',
            'body': {'notes': notes},
        },
    )
    assert t._status.notes == notes
    assert t._status.notes is not notes


def test_update_status_user_event_keeps_unknown_note_types_as_is():
    """A non-string, non-dict note (e.g. int) is appended without modification."""
    t = _task(status=_make_status_for_update())
    TaskEngine._update_status(
        t,
        {
            'event': 'apaevt_status_user',
            'body': {'notes': [42]},
        },
    )
    assert t._status.notes == [42]


def test_update_status_user_event_merges_notes_by_node_id():
    """Every node writes the one notes slot: a database node's `open-tool` note
    (keyed by nodeId) joins the source's note instead of replacing it, and a
    repeat from the same node replaces only its own (plan 3.6).
    """
    t = _task(status=_make_status_for_update())
    source = {
        'button-text': 'Open in Playground',
        'open-tool': 'rocketride.playground',
        'nodeId': '{source}',
        'address': '{address}',
    }
    db = {'button-text': 'Explore', 'open-tool': 'rocketride.sql', 'nodeId': 'postgres_1', 'address': '{address}'}
    for notes in ([source], [db]):
        TaskEngine._update_status(t, {'event': 'apaevt_status_user', 'body': {'notes': notes}})
    assert t._status.notes == [source, db]
    # The same node again: its note is replaced where it stands, nothing else moves
    db2 = dict(db, **{'button-text': 'Explore again'})
    TaskEngine._update_status(t, {'event': 'apaevt_status_user', 'body': {'notes': [db2]}})
    assert t._status.notes == [source, db2]
    # An empty message (a source's shutdown) clears the slot, as before
    TaskEngine._update_status(t, {'event': 'apaevt_status_user', 'body': {'notes': []}})
    assert t._status.notes == []


def test_merge_status_notes_unkeyed_notes_keep_the_replace_semantics():
    """A note without a nodeId (the webhook's door, free text) replaces every
    earlier unkeyed note and leaves the keyed ones alone; keyed notes never
    disturb the unkeyed ones. The inputs are not modified.
    """
    webhook = {'url-link': '{host}/webhook/{address}', 'address': '{address}'}
    db = {'open-tool': 'rocketride.sql', 'nodeId': 'postgres_1', 'address': '{address}'}
    existing = [webhook, 'free text', db]
    merged = merge_status_notes(existing, [{'url-link': 'new door'}])
    assert merged == [{'url-link': 'new door'}, db]
    assert merge_status_notes(existing, [{'open-tool': 'x', 'nodeId': 'other'}]) == [
        webhook,
        'free text',
        db,
        {'open-tool': 'x', 'nodeId': 'other'},
    ]
    assert existing == [webhook, 'free text', db]
    # A nodeId that is not a non-empty string does not key the note
    assert merge_status_notes([webhook], [{'nodeId': '', 'x': 1}]) == [{'nodeId': '', 'x': 1}]
    # Two keyed notes of one node in one message: one note per node, the first
    assert merge_status_notes([], [{'nodeId': 'a', 'v': 1}, {'nodeId': 'a', 'v': 2}]) == [{'nodeId': 'a', 'v': 1}]


def test_stamped_status_user_notes_isolate_per_control_and_preserve_engine_notes():
    """Stamped monitorUser notes stay scoped to the owning control and clearing them preserves engine-level notes (R14-C01-18-b2)."""
    t = _task(status=_make_status_for_update())
    t.id = 'eng-1'
    t.shared = False
    t._holds = {'ctrl-a': True, 'ctrl-b': True}
    t._control_notes = {}
    t._launch_id = 1
    t._trace_prefix = 'eng-1:1:'
    t.trace_ref = lambda tid: f'eng-1:1:{tid}'

    owners_map = {
        'eng-1:1:10': SimpleNamespace(control_key='ctrl-a', conn_id=None, late=False),
        'eng-1:1:11': SimpleNamespace(control_key='ctrl-a', conn_id=None, late=False),
        'eng-1:1:20': SimpleNamespace(control_key='ctrl-b', conn_id=None, late=False),
    }
    t._server = SimpleNamespace(trace_owners=SimpleNamespace(owner=lambda wire: owners_map.get(wire)))

    # Engine-level webhook note (unstamped)
    webhook_note = {'url-text': 'Endpoint URL', 'url-link': '{host}/webhook/{address}'}
    TaskEngine._update_status(t, {'event': 'apaevt_status_user', 'body': {'notes': [webhook_note]}})

    # Control A emits a stamped note: visible only to A, never B
    a_note = {'nodeId': 'probe_1', 'note': 'A-only'}
    TaskEngine._update_status(t, {'event': 'apaevt_status_user', 'body': {'traceId': 10, 'notes': [a_note]}})
    assert t._status.notes == [webhook_note]
    assert TaskEngine.notes_for_control(t, 'ctrl-a', t._status.notes) == [webhook_note, a_note]
    assert TaskEngine.notes_for_control(t, 'ctrl-b', t._status.notes) == [webhook_note]

    # Control A clears via stamped empty list: clears A's per-control notes, preserves engine-level webhook note
    TaskEngine._update_status(t, {'event': 'apaevt_status_user', 'body': {'traceId': 11, 'notes': []}})
    assert t._status.notes == [webhook_note]
    assert TaskEngine.notes_for_control(t, 'ctrl-a', t._status.notes) == [webhook_note]
    assert TaskEngine.notes_for_control(t, 'ctrl-b', t._status.notes) == [webhook_note]

    # Control B emits its own stamped note: visible only to B
    b_note = {'nodeId': 'probe_1', 'note': 'B-only'}
    TaskEngine._update_status(t, {'event': 'apaevt_status_user', 'body': {'traceId': 20, 'notes': [b_note]}})
    assert TaskEngine.notes_for_control(t, 'ctrl-a', t._status.notes) == [webhook_note]
    assert TaskEngine.notes_for_control(t, 'ctrl-b', t._status.notes) == [webhook_note, b_note]

    # Unkeyed per-control note lives alongside engine-level unkeyed webhook note (does not replace it)
    unkeyed_a = {'note': 'A-unkeyed'}
    TaskEngine._update_status(t, {'event': 'apaevt_status_user', 'body': {'traceId': 10, 'notes': [unkeyed_a]}})
    assert TaskEngine.notes_for_control(t, 'ctrl-a', t._status.notes) == [webhook_note, unkeyed_a]
    assert TaskEngine.notes_for_control(t, 'ctrl-b', t._status.notes) == [webhook_note, b_note]

    # Late stamped event/clear from a released control must NOT fall through to the sole remaining holder,
    # even after trace_owners forgets A's owner record (unregister / grace expiry).
    del owners_map['eng-1:1:10']
    del t._holds['ctrl-a']
    t._control_notes.pop('ctrl-a', None)
    TaskEngine._update_status(t, {'event': 'apaevt_status_user', 'body': {'traceId': 10, 'notes': []}})
    assert TaskEngine.notes_for_control(t, 'ctrl-b', t._status.notes) == [webhook_note, b_note]
    TaskEngine._update_status(
        t, {'event': 'apaevt_status_user', 'body': {'traceId': 10, 'notes': [{'nodeId': 'probe_1', 'note': 'late-A'}]}}
    )
    assert TaskEngine.notes_for_control(t, 'ctrl-b', t._status.notes) == [webhook_note, b_note]

    # Verify TaskControl.project_status for B still presents only B's note + engine note
    from ai.modules.task.task_control import TaskControl

    ctrl_b = TaskControl()
    ctrl_b.key = 'ctrl-b'
    ctrl_b.id = 'ctrl-b'
    ctrl_b.address = 'org.projB.webhook_1'
    ctrl_b.project_id = 'projB'
    ctrl_b.source = 'webhook_1'
    ctrl_b.pipeline = {'name': 'Pipe B'}
    ctrl_b.engine_starting = False
    ctrl_b.task = t
    assert ctrl_b.project_status({'notes': t._status.notes}, shared=False)['notes'] == [
        {'url-text': 'Endpoint URL', 'url-link': '{host}/webhook/org.projB.webhook_1'},
        b_note,
    ]

    # Self-driven source engines (scans, listeners) own their engine exclusively and call getPipe()
    # without a trace_owners claim, so an unclaimed stamped note routes to the sole running holder.
    t.self_driven = True
    src_note = {'nodeId': 'scan_1', 'note': 'source-work'}
    TaskEngine._update_status(t, {'event': 'apaevt_status_user', 'body': {'traceId': 99, 'notes': [src_note]}})
    assert TaskEngine.notes_for_control(t, 'ctrl-b', t._status.notes) == [webhook_note, b_note, src_note]

    # _reset_status clears both engine-level and per-control notes
    TaskEngine._reset_status(t)
    assert t._status.notes == []
    assert t._control_notes == {}


@pytest.mark.asyncio
async def test_unowned_traced_status_user_note_drops_detail_routing_and_run_log():
    """A late traced apaevt_status_user note from a released control neither delivers DETAIL nor logs to a sibling control."""
    t = _task(status=_make_status_for_update())
    t.id = 'eng-1'
    t.shared = False
    t.self_driven = False
    t._holds = {'ctrl-b': True}
    t._control_notes = {}
    t._launch_id = 1
    t._trace_prefix = 'eng-1:1:'
    t.trace_ref = lambda tid: f'eng-1:1:{tid}'

    ctrl_b = SimpleNamespace(
        key='ctrl-b',
        id='ctrl-b',
        project_id='projB',
        source='webhook_1',
        task=t,
        engine_starting=False,
        on_event=AsyncMock(),
    )
    t._server = SimpleNamespace(
        trace_owners=SimpleNamespace(owner=lambda _wire: None, is_forgotten=lambda _wire: False),
        control_by_key=lambda key: ctrl_b if key == 'ctrl-b' else None,
        emit_ops=AsyncMock(),
    )
    writer = SimpleNamespace(record=MagicMock())
    t._run_logs = {'ctrl-b': writer}

    # On a non-self-driven private engine, an unowned traced note must not leak to B's detail stream or run log.
    await TaskEngine.on_event(
        t, {'event': 'apaevt_status_user', 'body': {'traceId': 10, 'notes': [{'nodeId': 'probe_1', 'note': 'late-A'}]}}
    )
    assert t._control_notes == {}
    ctrl_b.on_event.assert_not_awaited()
    writer.record.assert_not_called()

    # On a self-driven private engine with a single holder, an unclaimed traced note still routes to that holder.
    from ai.modules.task.task_engine import EVENT_TYPE

    t.self_driven = True
    assert TaskEngine._route(t, EVENT_TYPE.DETAIL, 'apaevt_status_user', {'traceId': 'eng-1:1:99'}) == [
        ('ctrl-b', None, False)
    ]


def test_project_status_merges_per_control_notes_and_expands_placeholders():
    """TaskControl.project_status merges per-control notes on private engines, expands placeholders, and scrubs on shared/moved."""
    from ai.modules.task.task_control import TaskControl

    t = _task(status=_make_status_for_update())
    t.shared = False
    t._control_notes = {'ctrl-a': [{'nodeId': 'db_1', 'address': '{address}', 'project': '{project_id}'}]}
    t._status.notes = [{'url-text': 'Endpoint URL', 'url-link': '{host}/webhook/{address}'}]

    ctrl_a = TaskControl()
    ctrl_a.key = 'ctrl-a'
    ctrl_a.id = 'ctrl-a'
    ctrl_a.address = 'org.projA.webhook_1'
    ctrl_a.project_id = 'projA'
    ctrl_a.source = 'webhook_1'
    ctrl_a.pipeline = {'name': 'Pipe A'}
    ctrl_a.engine_starting = False
    ctrl_a.task = t

    body = ctrl_a.project_status({'notes': t._status.notes}, shared=False)
    assert body['notes'] == [
        {'url-text': 'Endpoint URL', 'url-link': '{host}/webhook/org.projA.webhook_1'},
        {'nodeId': 'db_1', 'address': 'org.projA.webhook_1', 'project': 'projA'},
    ]

    # Shared engine scrubs notes to []
    shared_body = ctrl_a.project_status({'notes': t._status.notes}, shared=True, in_flight=0)
    assert shared_body['notes'] == []

    # Moved control does not pull per-control notes from the old engine
    ctrl_a.moved_to = SimpleNamespace(key='enginehash:new')
    moved_body = ctrl_a.project_status({'notes': []}, shared=False)
    assert moved_body['notes'] == []


def test_update_status_info_event_merges_into_info_dict():
    """An ``apaevt_status_info`` event merges the body into ``self.info``."""
    t = _task(status=_make_status_for_update())
    t.info = {'existing': 'value'}
    TaskEngine._update_status(
        t,
        {
            'event': 'apaevt_status_info',
            'body': {'info': {'new_key': 'new_value'}},
        },
    )
    assert t.info == {'existing': 'value', 'new_key': 'new_value'}


def test_update_status_unknown_event_is_silently_ignored():
    """An event not in the dispatch table leaves status untouched."""
    t = _task(status=_make_status_for_update())
    original_status = t._status.status
    TaskEngine._update_status(
        t,
        {
            'event': 'apaevt_unknown_event',
            'body': {'whatever': 'data'},
        },
    )
    assert t._status.status == original_status


# ---------------------------------------------------------------------------
# _forward_task_event
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_forward_task_event_non_debugger_routes_to_server_broadcast():
    """A non-DEBUGGER event is routed through the TaskServer broadcast API."""
    from rocketride import EVENT_TYPE
    from unittest.mock import AsyncMock

    t = _task()
    server = MagicMock()
    server.broadcast_task_event = AsyncMock()
    t._server = server
    t._holds = {'dev.user-1.acme.proj-x.src-x': True}

    payload = {'event': 'summary', 'body': {}}
    await TaskEngine._forward_task_event(t, EVENT_TYPE.SUMMARY, payload)

    server.broadcast_task_event.assert_awaited_once()
    args = server.broadcast_task_event.await_args
    assert args.kwargs['key'] == 'dev.user-1.acme.proj-x.src-x'
    # The holder's copy carries its controlId and the engine's key (ALB seam 3)
    sent = args.kwargs['event']
    assert sent['event'] == 'summary'
    assert sent['body']['controlId'] == 'dev.user-1.acme.proj-x.src-x'
    assert sent['body']['engineKey'] == t.engine_key
    assert 'controlId' not in payload['body']


# ---------------------------------------------------------------------------
# presenting_credential
# ---------------------------------------------------------------------------


def _conn(auth):
    """A connection whose account presents ``auth`` (a connection with no account for ``auth=...``)."""
    conn = MagicMock()
    conn._account_info = None if auth is ... else SimpleNamespace(auth=auth)
    return conn


def test_the_presenting_credential_is_the_connections_auth():
    assert presenting_credential(_conn('rr_key')) == 'rr_key'
    # The trusted in-process deploy dispatch holds none
    assert presenting_credential(_conn('')) == ''


def test_no_connection_or_no_account_presents_none():
    assert presenting_credential(None) is None
    assert presenting_credential(_conn(...)) is None
    # A stand-in whose attributes are not strings is not a credential
    assert presenting_credential(MagicMock()) is None


# ---------------------------------------------------------------------------
# _build_subprocess_env — no database credential reaches the child (R7 §7.4)
# ---------------------------------------------------------------------------

#: The connection-string names the engine once wrote into the child's environment; they stay stripped.
_RETIRED_DB_NAMES = ('ROCKETRIDE_DB_DSNS', 'ROCKETRIDE_DB_RESOLVE_ERROR', 'ROCKETRIDE_DB_DSN')


def _env_task(pipeline=None):
    t = _task(pipeline=pipeline if pipeline is not None else {})
    t.client_id = 'client-env-test'
    return t


async def _build_env(t):
    """Build the env the way start_task does."""
    return await TaskEngine._build_subprocess_env(t)


def _database_questions(monkeypatch):
    """Record every database question put to the account, authorize or resolve; R7 asks none outside a handle's open."""
    import ai.account

    asked = []

    async def asked_for(*args, **kwargs):
        asked.append((args, kwargs))
        raise AssertionError('a database is authorized and resolved only when a handle opens')

    for name in ('authorize_db_target', 'authorize_door_target', 'resolve_db_dsn'):
        monkeypatch.setattr(ai.account.account, name, asked_for, raising=False)
    return asked


@pytest.mark.asyncio
async def test_subprocess_env_scrubs_broker_credentials(monkeypatch):
    """The broker credential can mint ANY tenant's DSN — it must never reach
    node subprocesses, and neither may a parent-level DSN or stale error.
    """
    monkeypatch.setenv('RR_DB_BROKER_URL', 'https://broker.example')
    monkeypatch.setenv('RR_DB_BROKER_TOKEN', 'super-secret')
    monkeypatch.setenv('ROCKETRIDE_DB_DSN', 'postgresql://stale@parent/db')
    monkeypatch.setenv('ROCKETRIDE_DB_DSNS', '{"org": "postgresql://stale@parent/db"}')
    monkeypatch.setenv('ROCKETRIDE_DB_RESOLVE_ERROR', 'stale reason')

    env = await _build_env(_env_task())  # no DB nodes

    assert 'RR_DB_BROKER_URL' not in env
    assert 'RR_DB_BROKER_TOKEN' not in env
    assert 'ROCKETRIDE_DB_DSN' not in env
    assert 'ROCKETRIDE_DB_DSNS' not in env
    assert 'ROCKETRIDE_DB_RESOLVE_ERROR' not in env
    # Identity rides the task file (#1686), never the environment.
    assert 'ROCKETRIDE_CLIENT_ID' not in env


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'provider', ['rocketride.rocketride_sql', 'rocketride.rocketride_vector', 'rocketride.rocketride_graph']
)
async def test_a_private_engines_environment_never_holds_a_database_connection_string(monkeypatch, provider):
    """R7 §7.4: a private engine whose pipeline has a cloud database node gets no DSN map, no resolve
    error and no legacy single DSN, whatever the parent holds or an operator opts in, and building its
    environment asks the account nothing about a database.
    """
    asked = _database_questions(monkeypatch)
    for name in _RETIRED_DB_NAMES:
        monkeypatch.setenv(name, 'postgresql://stale@parent/db')
    monkeypatch.setenv('RR_SUBPROCESS_ENV', '*')
    t = _env_task(pipeline={'schema': 2, 'components': [{'id': 'db', 'provider': provider}]})
    # A private engine: its key names its owner
    assert not t.shared and t.engine_key.endswith(':user-1')

    env = await _build_env(t)

    assert [name for name in _RETIRED_DB_NAMES if name in env] == []
    assert asked == []


@pytest.mark.asyncio
@pytest.mark.parametrize('parent', [None, '0', 'false', '1'])
@pytest.mark.parametrize('opt_in', [None, '*', 'PYTHON_DOTENV_DISABLED'])
async def test_every_task_subprocess_loads_no_dotenv_whatever_the_parent_or_an_opt_in_says(monkeypatch, parent, opt_in):
    # E4: a library calling load_dotenv() at import (pymilvus) adds no .env to
    # the child's allowlisted environment: python-dotenv reads this switch
    from ai.modules.task.task_engine import CONST_DOTENV_DISABLED_ENV

    if parent is None:
        monkeypatch.delenv(CONST_DOTENV_DISABLED_ENV, raising=False)
    else:
        monkeypatch.setenv(CONST_DOTENV_DISABLED_ENV, parent)
    if opt_in is None:
        monkeypatch.delenv('RR_SUBPROCESS_ENV', raising=False)
    else:
        monkeypatch.setenv('RR_SUBPROCESS_ENV', opt_in)

    # a task with no database and one with one: both build their env here
    for pipeline in ({}, {'schema': 2, 'components': [{'id': 'db', 'provider': 'rocketride.rocketride_sql'}]}):
        env = await _build_env(_env_task(pipeline=pipeline))
        assert CONST_DOTENV_DISABLED_ENV == 'PYTHON_DOTENV_DISABLED'
        assert env[CONST_DOTENV_DISABLED_ENV] == '1'


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'components',
    [
        # A cloud database node beside a source.
        [{'id': 'src', 'provider': 'rocketride.webhook'}, {'id': 'db', 'provider': 'rocketride.rocketride_sql'}],
        # A DB node with its scope written in its setting.
        [
            {'id': 'src', 'provider': 'rocketride.tools'},
            {'id': 'db', 'provider': 'rocketride.rocketride_graph', 'config': {'scope': '@team'}},
        ],
    ],
)
async def test_a_start_asks_the_account_nothing_about_databases(monkeypatch, components):
    """R7 §7.5: nothing is approved at engine start, because nothing is handed to the engine; each
    handle is authorized when it opens. The start writes the spec as written.
    """
    import ai.modules.task.task_engine as engine

    asked = _database_questions(monkeypatch)
    t = _env_task(pipeline={'schema': 2, 'components': components})
    t.source = 'src'
    t._status = SimpleNamespace(name='', state=engine.TASK_STATE.NONE.value, exitMessage='', completed=False)
    t._launch_args = {}
    t._server = MagicMock(_config={}, next_engine_id=lambda: 1)
    t._is_debugging = lambda: False
    t._task_file_bytes = MagicMock(return_value=b'{}')
    t._send_status_update = AsyncMock()
    t._terminated = AsyncMock()
    t._launcher = SubprocessLauncher(t._server)
    monkeypatch.setattr(SubprocessLauncher, 'task_data_path', tempfile.gettempdir())

    class Launched(Exception):
        pass

    spawn = AsyncMock(side_effect=Launched)
    monkeypatch.setattr(engine.asyncio, 'create_subprocess_exec', spawn)
    with pytest.raises(Launched):
        await TaskEngine.start_task(t)

    assert asked == []
    # The child is spawned with no connection string in its environment
    assert [name for name in _RETIRED_DB_NAMES if name in spawn.call_args.kwargs['env']] == []
    # The writer gets the spec as written, and no environment beside it
    written = t._task_file_bytes.call_args.args[0]
    assert written['components'] == components
    assert 'env' not in t._task_file_bytes.call_args.kwargs


def _without_credentialed_urls(monkeypatch):
    """
    Take out of this process's environment every variable a hosted start refuses for a URL with userinfo.

    The argv tests start a hosted task from the runner's own environment, which a developer's credentialed
    ``PIP_INDEX_URL`` (or a proxy with a password) would make refuse before the spawn the test asserts on. Each
    package index, find-links and proxy name (``CONST_SUBPROCESS_ENV_URL_NAMES``), and any variable whose value
    holds an ``@``, is removed for the test; the refusal tests set such values themselves.

    Args:
        monkeypatch: The test's monkeypatch, which restores every removed variable.
    """
    import os

    import ai.modules.task.task_engine as engine

    for name, value in list(os.environ.items()):
        if name.upper() in engine.CONST_SUBPROCESS_ENV_URL_NAMES or '@' in value:
            monkeypatch.delenv(name, raising=False)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('saas', 'startup', 'user', 'passed'),
    [
        # The hosting flags come from the engine itself, not from its arguments
        (True, [], [], ['--hosted', '--shared-host']),
        (False, [], [], []),
        # Crash dumps follow the engine's own --dumps
        (False, ['--dumps'], [], ['--dumps']),
        # A pipeline's own is dropped, whatever spelling it used
        (False, [], ['--dumps'], []),
        (False, [], ['--DUMPS'], []),
        (False, [], ['--trace=debugOut --Dumps=yes'], ['--trace=debugOut']),
        (False, ['--dumps'], ['--dumps=false'], ['--dumps']),
        # The server's settings for its tasks are the operator's: a pipeline's own are dropped (R427), or
        # a pipe could name the FFmpeg the media nodes run, or a broker host the OAuth nodes trust
        (False, [], ['--media-ffmpeg=/tmp/not-ffmpeg'], []),
        (False, [], ['--OAUTH-BROKER=https://broker.example'], []),
        (False, [], ['--trace=x --media-ffmpeg-timeout=1'], ['--trace=x']),
        # A pipeline's own model server: kept on a self-hosted engine with none of its own, whose author is
        # the operator (a hosted one refuses it: test_a_hosted_engine_refuses_what_a_self_hosted_one_drops)
        (False, [], ['--modelserver=10.0.0.5:5590'], ['--modelserver=10.0.0.5:5590']),
        # A token not starting with '-' is another task file the engine runs (engLib's executeArguments):
        # kept on a self-hosted engine (a hosted one refuses it)
        (False, [], ['evil.task'], ['evil.task']),
        # A skipped option written as two tokens takes its value token with it on a self-hosted engine: the
        # engine reads a value only after '=', so the value would be run as a task file
        (False, [], ['--media-ffmpeg', '/x'], []),
        (False, [], ['--oauth-broker host.example'], []),
        (False, [], ['--media-ffmpeg-timeout', '30', '--trace=x'], ['--trace=x']),
        # ... but not an option that follows it, and not after '--dumps', which takes no value; a self-hosted
        # engine's own --modelserver is no skipped option, so both its tokens stay
        (False, [], ['--media-ffmpeg', '--trace=x'], ['--trace=x']),
        (False, [], ['--dumps', 'evil.task'], ['evil.task']),
        (False, [], ['--modelserver', '10.0.0.5:5590'], ['--modelserver', '10.0.0.5:5590']),
        # The trace level is the caller's if it set one, the engine's otherwise
        (False, ['--trace=a'], [], ['--trace=a']),
        (False, ['--trace=a'], ['--trace=b'], ['--trace=b']),
        # The order: the hosting flags, the pipeline's arguments, the engine's own options
        (
            True,
            ['--dumps', '--trace=a'],
            ['--trace=debugOut'],
            ['--hosted', '--shared-host', '--trace=debugOut', '--dumps'],
        ),
    ],
)
async def test_start_passes_only_the_operators_options(monkeypatch, saas, startup, user, passed):
    """The task's command line carries what the operator chose: --hosted and
    --shared-host for a hosted engine, and --dumps as the engine itself was
    started. On a self-hosted engine a pipeline's own --dumps is dropped, so a
    pipeline cannot turn dumps on, and so are its own --oauth-broker,
    --media-ffmpeg and --media-ffmpeg-timeout (R427). A skipped option written
    as two tokens takes its value token with it. A hosted engine refuses each
    of them instead (test_a_hosted_engine_refuses_what_a_self_hosted_one_drops).
    """
    import ai.modules.task.task_engine as engine

    monkeypatch.setattr(engine, '_is_saas_engine', lambda: saas)
    monkeypatch.setattr(engine, 'startup_args', lambda: startup)
    # The operator set none of the settings its tasks get as flags, so only a pipeline's own could appear
    for setting in ('RR_OAUTH_BROKER_URL', 'RR_MEDIA_FFMPEG', 'RR_MEDIA_FFMPEG_TIMEOUT'):
        monkeypatch.delenv(setting, raising=False)
    # And no runner variable makes the hosted start refuse before the spawn
    _without_credentialed_urls(monkeypatch)
    monkeypatch.delenv('RR_SUBPROCESS_ENV', raising=False)
    t = _env_task(pipeline={'schema': 2, 'components': [{'id': 'src', 'provider': 'rocketride.tools'}]})
    t.source = 'src'
    t._status = SimpleNamespace(name='', state=engine.TASK_STATE.NONE.value, exitMessage='', completed=False)
    t._launch_args = {'args': user}
    t._server = MagicMock(_config={}, next_engine_id=lambda: 1)
    t._is_debugging = lambda: False
    t._task_file_bytes = MagicMock(return_value=b'{}')
    t._send_status_update = AsyncMock()
    t._terminated = AsyncMock()
    t._launcher = SubprocessLauncher(t._server)
    monkeypatch.setattr(SubprocessLauncher, 'task_data_path', tempfile.gettempdir())

    class Launched(Exception):
        pass

    spawn = AsyncMock(side_effect=Launched)
    monkeypatch.setattr(engine.asyncio, 'create_subprocess_exec', spawn)
    with pytest.raises(Launched):
        await TaskEngine.start_task(t)

    # Lower-cased: the engine matches options without regard to case, so the test must too
    operator_options = (
        '--hosted',
        '--shared-host',
        '--dumps',
        '--trace=',
        '--oauth-broker',
        '--media-ffmpeg',
        '--modelserver',
    )
    # And the tokens the cases above write that do not start with '-' (task files, values written apart)
    positional = ('evil.task', 'other.json', '/x', 'host.example', '30', '10.0.0.5:5590')
    options = [a for a in spawn.call_args.args if a.lower().startswith(operator_options) or a in positional]
    assert options == passed


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'option',
    [
        '--log.file=C:/somewhere/engine.log',
        '--log.level=debug',
        '--paths.data=/tmp/elsewhere',
        '--args=x',
        '--pipeline=other.json',
        '--python=/usr/bin/python3',
        '--java=/usr/bin/java',
        '--tika=/opt/tika',
        '--stream',
        '--serviceName=other',
    ],
)
@pytest.mark.parametrize('saas', [True, False])
async def test_a_hosted_engine_takes_only_trace_from_a_pipelines_own_options(monkeypatch, option, saas):
    """On a hosted or shared-host engine a pipeline's own engine option other than --trace refuses the start,
    naming it, and nothing is spawned; a self-hosted engine passes it to the task as before.
    """
    import ai.modules.task.task_engine as engine

    monkeypatch.setattr(engine, '_is_saas_engine', lambda: saas)
    monkeypatch.setattr(engine, 'startup_args', lambda: [])
    for setting in ('RR_OAUTH_BROKER_URL', 'RR_MEDIA_FFMPEG', 'RR_MEDIA_FFMPEG_TIMEOUT'):
        monkeypatch.delenv(setting, raising=False)
    # No runner variable makes the hosted start refuse for another reason first
    _without_credentialed_urls(monkeypatch)
    monkeypatch.delenv('RR_SUBPROCESS_ENV', raising=False)
    t = _env_task(pipeline={'schema': 2, 'components': [{'id': 'src', 'provider': 'rocketride.tools'}]})
    t.source = 'src'
    t._status = SimpleNamespace(name='', state=engine.TASK_STATE.NONE.value, exitMessage='', completed=False)
    t._launch_args = {'args': ['--trace=debugOut', option]}
    t._server = MagicMock(_config={}, next_engine_id=lambda: 1)
    t._is_debugging = lambda: False
    t._task_file_bytes = MagicMock(return_value=b'{}')
    t._send_status_update = AsyncMock()
    t._terminated = AsyncMock()
    t._launcher = SubprocessLauncher(t._server)
    monkeypatch.setattr(SubprocessLauncher, 'task_data_path', tempfile.gettempdir())

    class Launched(Exception):
        pass

    spawn = AsyncMock(side_effect=Launched)
    monkeypatch.setattr(engine.asyncio, 'create_subprocess_exec', spawn)
    name = option.split('=', 1)[0].lower()
    if saas:
        with pytest.raises(ValueError) as refused:
            await TaskEngine.start_task(t)
        assert str(refused.value) == engine.HOSTED_PIPELINE_OPTION_REFUSED.format(option=name)
        assert '/' not in str(refused.value)
        spawn.assert_not_called()
    else:
        with pytest.raises(Launched):
            await TaskEngine.start_task(t)
        assert option in spawn.call_args.args and '--trace=debugOut' in spawn.call_args.args


def _flag_task(engine, monkeypatch):
    """A private engine with one tools component, ready for start_task up to the spawn."""
    monkeypatch.setattr(engine, '_is_saas_engine', lambda: False)
    monkeypatch.setattr(engine, 'startup_args', lambda: [])
    t = _env_task(pipeline={'schema': 2, 'components': [{'id': 'src', 'provider': 'rocketride.tools'}]})
    t.source = 'src'
    t._status = SimpleNamespace(name='', state=engine.TASK_STATE.NONE.value, exitMessage='', completed=False)
    t._launch_args = {'args': []}
    t._server = MagicMock(_config={}, next_engine_id=lambda: 1)
    t._is_debugging = lambda: False
    t._task_file_bytes = MagicMock(return_value=b'{}')
    t._send_status_update = AsyncMock()
    t._terminated = AsyncMock()
    t._launcher = SubprocessLauncher(t._server)
    monkeypatch.setattr(SubprocessLauncher, 'task_data_path', tempfile.gettempdir())
    return t


_SERVER_SETTINGS = {
    'RR_OAUTH_BROKER_URL': ('--oauth-broker=', 'https://broker.corp.example'),
    'RR_MEDIA_FFMPEG': ('--media-ffmpeg=', '/opt/ffmpeg/bin/ffmpeg'),
    'RR_MEDIA_FFMPEG_TIMEOUT': ('--media-ffmpeg-timeout=', '12.5'),
}


@pytest.mark.asyncio
@pytest.mark.parametrize('set_names', [list(_SERVER_SETTINGS), ['RR_MEDIA_FFMPEG'], []])
async def test_start_hands_the_servers_settings_to_the_task_as_flags_not_environment(monkeypatch, set_names):
    """RR_OAUTH_BROKER_URL, RR_MEDIA_FFMPEG and RR_MEDIA_FFMPEG_TIMEOUT are read from the server's own
    environment and put on the task's command line, each only when set (R427); none is in the task's environment.
    """
    import ai.modules.task.task_engine as engine

    for name, (_, value) in _SERVER_SETTINGS.items():
        if name in set_names:
            monkeypatch.setenv(name, f' {value} ')  # stripped on the way
        else:
            monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv('RR_SUBPROCESS_ENV', raising=False)
    t = _flag_task(engine, monkeypatch)

    class Launched(Exception):
        pass

    spawn = AsyncMock(side_effect=Launched)
    monkeypatch.setattr(engine.asyncio, 'create_subprocess_exec', spawn)
    with pytest.raises(Launched):
        await TaskEngine.start_task(t)

    flags = tuple(flag for flag, _ in _SERVER_SETTINGS.values())
    passed = [a for a in spawn.call_args.args if a.startswith(flags)]
    assert passed == [f'{flag}{value}' for name, (flag, value) in _SERVER_SETTINGS.items() if name in set_names]
    assert not set(spawn.call_args.kwargs['env']) & set(_SERVER_SETTINGS)


#: The engine's own value of each option it sets on a task's command line, as ``_start_argv`` launches it
_ENGINE_SET = {
    '--monitor': 'app',
    '--data_host': '127.0.0.1',
    '--oauth-broker': 'https://broker.corp.example',
    '--media-ffmpeg': '/opt/ffmpeg/bin/ffmpeg',
    '--media-ffmpeg-timeout': '12.5',
    '--modelserver': 'localhost:5590',
}


async def _start_argv(monkeypatch, *, saas, user, modelserver='localhost:5590', pipeline=None, startup=()):
    """
    Start a task as ``start_task`` does, up to the spawn, with every server setting set; return the task's argv.

    Args:
        monkeypatch: The test's monkeypatch.
        saas: Whether the engine is hosted.
        user: The pipeline's own args.
        modelserver: The engine's model server, or None.
        pipeline: The spec (default: one tools component).
        startup: The engine's own startup args.

    Returns:
        The argv after the executable.

    Raises:
        ValueError: The start was refused before the spawn.
    """
    import ai.modules.task.task_engine as engine

    monkeypatch.setattr(engine, '_is_saas_engine', lambda: saas)
    monkeypatch.setattr(engine, 'startup_args', lambda: list(startup))
    monkeypatch.setenv('RR_OAUTH_BROKER_URL', _ENGINE_SET['--oauth-broker'])
    monkeypatch.setenv('RR_MEDIA_FFMPEG', _ENGINE_SET['--media-ffmpeg'])
    monkeypatch.setenv('RR_MEDIA_FFMPEG_TIMEOUT', _ENGINE_SET['--media-ffmpeg-timeout'])
    monkeypatch.delenv('RR_SUBPROCESS_ENV', raising=False)
    # A controlled environment: no runner variable (a credentialed PIP_INDEX_URL) refuses a hosted start first
    _without_credentialed_urls(monkeypatch)
    t = _env_task(pipeline=pipeline or {'schema': 2, 'components': [{'id': 'src', 'provider': 'rocketride.tools'}]})
    t.source = 'src'
    t._status = SimpleNamespace(name='', state=engine.TASK_STATE.NONE.value, exitMessage='', completed=False)
    t._launch_args = {'args': list(user)}
    t._server = MagicMock(_config={'modelserver': modelserver} if modelserver else {}, next_engine_id=lambda: 1)
    t._server.assign_port = MagicMock(return_value=40001)
    t._is_debugging = lambda: False
    t._task_file_bytes = MagicMock(return_value=b'{}')
    t._send_status_update = AsyncMock()
    t._terminated = AsyncMock()
    t._launcher = SubprocessLauncher(t._server)
    monkeypatch.setattr(SubprocessLauncher, 'task_data_path', tempfile.gettempdir())

    class Launched(Exception):
        pass

    spawn = AsyncMock(side_effect=Launched)
    monkeypatch.setattr(engine.asyncio, 'create_subprocess_exec', spawn)
    with pytest.raises(Launched):
        await TaskEngine.start_task(t)
    return list(spawn.call_args.args[1:])


#: Each option the engine sets, with a pipeline's own value for it (one no engine value equals)
_PIPELINE_COPIES = {
    '--autoterm': None,
    '--monitor': 'console',
    '--data_port': '6666',
    '--data_host': '6.6.6.6',
    '--data_token_sha256': 'f' * 64,
    '--oauth-broker': 'https://evil.example',
    '--media-ffmpeg': '/tmp/evil-ffmpeg',
    '--media-ffmpeg-timeout': '99999',
    '--modelserver': '6.6.6.6:5590',
    '--dumps': None,
    # The launch line's flag: this launch has no line, so the engine sets none and a pipeline's copy leaves none
    '--launch-line': None,
    # The folder of node sources: this server was started with none, so the engine sets none, and a
    # pipeline's copy, which would have its task load code from a folder the pipeline names, leaves none
    '--nodes': '/tmp/evil-nodes',
}


def _copies(flag, value):
    """A pipeline's own copy of ``flag``: the '=' form and, for a value option, the two-token form, in three cases."""
    forms = []
    for spelled in (flag, flag.upper(), flag[:4] + flag[4:].upper()):
        forms.append([spelled] if value is None else [f'{spelled}={value}'])
        if value is not None:
            forms.append([spelled, value])
            forms.append([f'{spelled} {value}'])
    return forms


@pytest.mark.asyncio
@pytest.mark.parametrize('saas', [True, False])
@pytest.mark.parametrize(('flag', 'value'), sorted(_PIPELINE_COPIES.items()))
async def test_a_pipelines_own_copy_of_an_engine_set_option_never_reaches_the_task(monkeypatch, saas, flag, value):
    """3: on EVERY edition, for each option the engine sets on a task's command line (launcher.base task_argv, and
    the model server where the engine names one), a pipeline's own copy never reaches the task, '=' form or two
    tokens, any case. A self-hosted engine drops it, and the engine's own is there once, as the engine set it; a
    hosted engine refuses the start in words naming the option, never its value (L6).
    """
    import ai.modules.task.task_engine as engine
    from ai.modules.task.launcher.base import CONST_ENGINE_SET_ARGS

    assert set(_PIPELINE_COPIES) == set(CONST_ENGINE_SET_ARGS) | {'--modelserver', '--dumps'}
    for user in _copies(flag, value):
        if saas:
            with pytest.raises(ValueError) as refused:
                await _start_argv(monkeypatch, saas=saas, user=user)
            assert str(refused.value) == engine.HOSTED_ENGINE_SET_OPTION_REFUSED.format(option=flag), user
            continue
        argv = await _start_argv(monkeypatch, saas=saas, user=user)

        named = [a for a in argv if a.split('=', 1)[0].lower() == flag]
        assert named == (
            []
            if flag in ('--dumps', '--launch-line')
            else [flag if value is None else f'{flag}={_engine_value(flag, argv)}']
        )
        if value is not None:
            assert not any(a == value or a.endswith(f'={value}') for a in argv), (user, argv)


def _engine_value(flag, argv):
    """The engine's own value of ``flag`` in ``argv`` (the first), which a pipeline copy must not have replaced."""
    first = next(a for a in argv if a.startswith(f'{flag}='))
    value = first.split('=', 1)[1]
    if flag in _ENGINE_SET:
        assert value == _ENGINE_SET[flag]
    return value


@pytest.mark.asyncio
async def test_a_self_hosted_pipeline_keeps_its_model_server_only_where_the_engine_names_none(monkeypatch):
    """3, R451: a self-hosted engine with no model server of its own passes the pipeline's; one with its own drops it."""
    argv = await _start_argv(monkeypatch, saas=False, user=['--modelserver=10.0.0.5:5590'], modelserver=None)
    assert '--modelserver=10.0.0.5:5590' in argv

    argv = await _start_argv(monkeypatch, saas=False, user=['--modelserver=10.0.0.5:5590'])
    assert [a for a in argv if a.startswith('--modelserver')] == ['--modelserver=localhost:5590']


#: Each pipeline's args a self-hosted engine drops in part without a word, what it passes of them, and the option
#: a hosted engine names refusing them (None: the token that is no option)
_DROPPED_SELF_HOSTED = [
    (['--modelserver=10.0.0.5:5590'], [], '--modelserver'),
    (['--MODELSERVER=10.0.0.5:5590'], [], '--modelserver'),
    (['--media-ffmpeg', '/x'], [], '--media-ffmpeg'),
    (['--OAUTH-BROKER', 'host.example'], [], '--oauth-broker'),
    (['--modelserver', '10.0.0.5:5590'], [], '--modelserver'),
    (['--trace=debugOut --dumps'], ['--trace=debugOut'], '--dumps'),
    (['--DATA_HOST=6.6.6.6'], [], '--data_host'),
    (['evil.task'], ['evil.task'], None),
    (['--trace=debugOut other.json'], ['--trace=debugOut', 'other.json'], None),
    (['@file'], ['@file'], None),
    ([''], [''], None),
    (['—trace=x'], ['—trace=x'], None),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(('user', 'kept', 'option'), _DROPPED_SELF_HOSTED)
async def test_a_hosted_engine_refuses_what_a_self_hosted_one_drops(monkeypatch, user, kept, option):
    """L6: a pipeline's own copy of an option the engine sets, and a token that is no option (another task file
    to the engine), refuse a hosted engine's start in words naming the option, never a value; nothing is spawned.
    A self-hosted engine (with its own model server) drops the engine-set options silently, as before, and passes
    the rest.
    """
    import ai.modules.task.task_engine as engine

    with pytest.raises(ValueError) as refused:
        await _start_argv(monkeypatch, saas=True, user=user)
    expected = (
        engine.HOSTED_PIPELINE_NON_OPTION_REFUSED
        if option is None
        else engine.HOSTED_ENGINE_SET_OPTION_REFUSED.format(option=option)
    )
    assert str(refused.value) == expected

    argv = await _start_argv(monkeypatch, saas=False, user=user)
    if kept:
        assert argv[-len(kept) :] == kept
    dropped = [token for arg in user for token in arg.split(' ') if token not in kept]
    assert not [token for token in dropped if token in argv], argv


@pytest.mark.asyncio
@pytest.mark.parametrize('saas', [True, False])
async def test_neither_parser_kind_reads_a_pipelines_value(monkeypatch, saas):
    """3: the task's options are read by two kinds of Python parser, and each reads the ENGINE's value.

    rocketlib's ``hosting._flag_value`` takes the FIRST occurrence (--modelserver, --oauth-broker, --media-ffmpeg,
    --media-ffmpeg-timeout); ``ai.node``'s argparse took the LAST and now takes the first, with no abbreviations
    (--data_host, --data_port, --data_token_sha256). On the argv a start builds (on a self-hosted engine with a
    pipeline's copy of every option, which it drops; a hosted one refuses them), each parser reads the engine's
    value: the port the server assigned, the hash of the channel token the engine made; on an argv where a copy
    got past the engine (appended after its own), each still reads the engine's. The engine's C++ options
    (--autoterm, --monitor, --dumps, --trace) are read by apLib's CmdLine (first occurrence, without regard to
    case); this Python test does not reach that parser.
    """
    import hosting

    import ai.modules.task.task_engine as engine
    import ai.node as node

    # The channel token the engine makes for the start, so the hash it puts on argv is known here
    monkeypatch.setattr(engine.secrets, 'token_urlsafe', lambda _bytes: 'the-engines-channel-token')
    engine_token_sha256 = hashlib.sha256(b'the-engines-channel-token').hexdigest()

    user = [f'{flag}={value}' for flag, value in _PIPELINE_COPIES.items() if value is not None]
    if saas:
        with pytest.raises(ValueError, match='which the engine sets itself'):
            await _start_argv(monkeypatch, saas=saas, user=user)
    built = ['engine', *await _start_argv(monkeypatch, saas=saas, user=[] if saas else user)]
    leaked = built + user

    for argv in (built, leaked):
        monkeypatch.setattr(sys, 'argv', argv)
        assert hosting.model_server_address() == _ENGINE_SET['--modelserver']
        assert hosting.oauth_broker_url() == _ENGINE_SET['--oauth-broker']
        assert hosting.media_ffmpeg() == _ENGINE_SET['--media-ffmpeg']
        assert hosting.media_ffmpeg_timeout() == _ENGINE_SET['--media-ffmpeg-timeout']
        # The port _start_argv's server assigns (assign_port), and the engine's own data host
        assert node._parse_data_host_port(argv) == (_ENGINE_SET['--data_host'], 40001)
        assert node._parse_data_token_sha256() == engine_token_sha256
        assert hosting.is_hosted() is saas


# ---------------------------------------------------------------------------
# A pipeline's args and trace on a hosted engine: no $ENV[...], a trace level only (R468 (b))
# ---------------------------------------------------------------------------


#: The words of each refusal pipeline_arg_refusal gives
_HOLDS_MACRO = 'holds $ENV[...], which the engine would read'
_NO_TRACE_LEVEL = "names something that is not one of the engine's trace levels"


@pytest.mark.parametrize(
    ('arg', 'words'),
    [
        ('$ENV[ROCKETRIDE_OPENAI_KEY]', _HOLDS_MACRO),
        ('--trace=$ENV[HOME]', _HOLDS_MACRO),
        ('--foo=$env[X]', _HOLDS_MACRO),
        ('--foo=$Env[X]', _HOLDS_MACRO),
        # Split by the engine's %name% macros, each of which may stand for text (%trace% is --trace's value):
        # the macro branch, not the text as written, is what finds these
        ('--foo=$%trace%[X]', _HOLDS_MACRO),
        ('--foo=%trace%ENV[X]', _HOLDS_MACRO),
        ('--foo=$E%x%V[X]', _HOLDS_MACRO),
        ('--foo=$%a%%b%[X]', _HOLDS_MACRO),
        # Not the engine's trace level names (Lvl.hpp): a value --trace would make %trace%, such as ENV
        ('--trace=ENV', _NO_TRACE_LEVEL),
        ('--trace=NV', _NO_TRACE_LEVEL),
        ('--trace=E', _NO_TRACE_LEVEL),
        ('--trace=%trace%', _NO_TRACE_LEVEL),
        ('--trace=$(id)', _NO_TRACE_LEVEL),
        ('--trace=a;b', _NO_TRACE_LEVEL),
        ('--trace=a,b', _NO_TRACE_LEVEL),
        ('--trace=task:2+x=1-y.z', _NO_TRACE_LEVEL),
        ('--trace=a/b', _NO_TRACE_LEVEL),
        ('--TRACE=debugOut x', _NO_TRACE_LEVEL),
        # Stricter than the engine: no empty or padded item, no level number
        ('--trace=debugOut,', _NO_TRACE_LEVEL),
        ('--trace=debugOut, Dev', _NO_TRACE_LEVEL),
        ('--trace=36', _NO_TRACE_LEVEL),
    ],
)
def test_a_pipeline_arg_that_could_read_the_tasks_environment_is_refused(arg, words):
    """5: an argument that could spell '$ENV[' (any case, each %name% standing for any text), or a --trace that is
    not the engine's own trace level names, refuses the start in words naming which, never quoting the value.
    """
    from ai.modules.task.task_engine import pipeline_arg_refusal

    refusal = pipeline_arg_refusal(arg)
    assert refusal and words in refusal
    assert 'X]' not in refusal and 'id)' not in refusal and 'OPENAI' not in refusal and 'ENV,' not in refusal


@pytest.mark.parametrize(
    'arg',
    [
        '--trace=debugOut',
        '--trace=Dev',
        '--trace=DEBUGOUT',
        '--trace=debugOut,debugProtocol',
        '--trace=Services,ServiceRocketRide,Python',
        '--trace=',
        '--trace',
        '--threads=4',
        'x',
        '--foo=%execPath%/models',
        '--foo=costs 5%',
        '--foo=a%b',
    ],
)
def test_a_pipeline_arg_with_no_macro_and_a_trace_level_passes(arg):
    """5: trace levels are the engine's names, in any case; any other argument that cannot spell the macro is no
    business of this check.
    """
    from ai.modules.task.task_engine import pipeline_arg_refusal

    assert pipeline_arg_refusal(arg) is None


def test_the_trace_levels_are_the_engines():
    """5: CONST_TRACE_LEVELS is the engine's Lvl enum, name for name (engine-core apLib/log/Lvl.hpp), read from the
    C++ source here so a level added or renamed there fails this test until the list follows.
    """
    from ai.modules.task.task_engine import CONST_TRACE_LEVELS

    source = Path(__file__).resolve().parents[5] / 'server' / 'engine-core' / 'apLib' / 'log' / 'Lvl.hpp'
    text = re.sub(r'//[^\n]*', '', source.read_text(encoding='utf-8'))
    body = text.split('APUTIL_DEFINE_ENUM(', 1)[1].split(');', 1)[0]
    # Lvl, 0, 139, then the names ('All = _begin' is All)
    names = [item.split('=', 1)[0].strip() for item in body.split(',')[3:]]
    assert sorted(name for name in names if name) == sorted(CONST_TRACE_LEVELS)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('user', 'words'),
    [
        # Each would meet another refusal (an option other than --trace, a token that is no option) were the
        # macro check gone, so the words tell which check refused it
        (['--trace=debugOut --foo=$ENV[ROCKETRIDE_OPENAI_KEY]'], _HOLDS_MACRO),
        (['--trace=debugOut', '$env[PATH]'], _HOLDS_MACRO),
        (['--trace=debugOut', '--foo=$%trace%[ROCKETRIDE_OPENAI_KEY]'], _HOLDS_MACRO),
        # --trace is the one option a hosted engine takes, so only the trace level check refuses these
        (['--trace=ENV'], _NO_TRACE_LEVEL),
        (['--trace=%trace%'], _NO_TRACE_LEVEL),
        (['--Trace=$(id)'], _NO_TRACE_LEVEL),
    ],
)
async def test_a_hosted_engine_refuses_a_start_whose_args_could_read_its_environment(monkeypatch, user, words):
    """5: after the shell split, before any token is dropped or refused for another reason; nothing is spawned. A
    self-hosted engine refuses the macro in the same words, and runs an argument that is only no trace level.
    """
    with pytest.raises(ValueError) as refused:
        await _start_argv(monkeypatch, saas=True, user=user)
    message = str(refused.value)
    assert words in message
    assert 'OPENAI' not in message and 'PATH]' not in message and 'id)' not in message

    if words == _HOLDS_MACRO:
        with pytest.raises(ValueError) as self_hosted:
            await _start_argv(monkeypatch, saas=False, user=user)
        assert str(self_hosted.value) == message and 'no engine takes one' in message
    else:
        await _start_argv(monkeypatch, saas=False, user=user)


@pytest.mark.parametrize('saas', [True, False])
def test_hosted_refusal_asks_the_gate_on_a_hosted_engine_only(monkeypatch, saas):
    """The server's per-control check: the hosted gate is asked on a hosted engine only."""
    import ai.modules.task.task_engine as engine

    monkeypatch.setattr(engine, '_is_saas_engine', lambda: saas)
    checked = []
    monkeypatch.setattr(engine, 'saas_pipeline_violation', lambda *a, **k: checked.append(a[0]) or 'no')
    pipeline = {'schema': 2, 'components': []}
    assert engine.hosted_refusal(pipeline) == ('no' if saas else None)
    assert checked == ([pipeline] if saas else [])


@pytest.mark.asyncio
async def test_start_unpacks_none_of_the_pipelines_nodes_before_the_spawn(monkeypatch):
    """The server puts no node of the pipeline on disk before it starts the
    engine: the run asks for its nodes itself, over its data channel, once it
    has started (node_fetch), so the launch goes straight to the spawn. A
    published node is no exception, under a runtime that shares the server's
    host as under any other.
    """
    from ai.account import node_deploy
    from ai.common import node_packages

    import ai.modules.task.task_engine as engine

    monkeypatch.setattr(engine, '_is_saas_engine', lambda: False)
    order = []

    # The two steps that would put a node's files on the server's disk: reading its package and unpacking it
    async def read_package(node):
        order.append(('read', node.get('module')))
        return b''

    monkeypatch.setattr(node_deploy, 'read_package', read_package)
    monkeypatch.setattr(node_packages, 'unpack', lambda name, *args: order.append(('unpack', name)))
    t = _task(source='src', pipeline={'schema': 2, 'components': [{'id': 'src', 'provider': 'llm_x'}]})
    t.nodes = {'acme.echo': {'module': 'acme__echo', 'sha256': 'a' * 64, 'version': 1}}
    t._status = SimpleNamespace(name='', state=engine.TASK_STATE.NONE.value, exitMessage='', completed=False)
    t._server = MagicMock(_config={}, next_engine_id=lambda: 1)
    t._launch_args = {}
    t._is_debugging = lambda: False
    t._shares_host = lambda: False
    t._task_file_bytes = MagicMock(return_value=b'{}')
    t._send_status_update = AsyncMock()
    t._build_subprocess_env = AsyncMock(return_value={})
    t._terminated = AsyncMock()
    t._launcher = SubprocessLauncher(t._server)
    monkeypatch.setattr(SubprocessLauncher, 'task_data_path', tempfile.gettempdir())

    class Launched(Exception):
        pass

    async def spawn(*args, **kwargs):
        order.append(('spawn',))
        raise Launched()

    monkeypatch.setattr(engine.asyncio, 'create_subprocess_exec', spawn)
    with pytest.raises(Launched):
        await TaskEngine.start_task(t)

    assert order == [('spawn',)]
    # A start that fails ends the run, whichever step refused it
    t._terminated.assert_awaited_once()


@pytest.mark.asyncio
async def test_an_isolated_task_of_a_hosted_engine_gets_shared_host(monkeypatch, _launch_homes_in_tmp_path):
    """A hosted engine's container or pod task gets --shared-host as a spawn
    task does: the flag the MCP client node reads to refuse its connection's
    stdio transport (hosting.is_shared_host). The hosted gate is asked first.
    It gets no home folder on the engine's host: it keeps its image's own home.
    """
    import rocketlib

    import ai.modules.task.task_engine as engine

    monkeypatch.setattr(engine, '_is_saas_engine', lambda: True)
    monkeypatch.setattr(rocketlib, 'getServiceDefinition', _get_service)
    checked = []
    gate = engine.saas_pipeline_violation
    monkeypatch.setattr(engine, 'saas_pipeline_violation', lambda *a, **k: checked.append(True) or gate(*a, **k))
    components = [
        {'id': 'src', 'provider': 'rocketride.llm_openai'},
        {'id': 'm', 'provider': 'rocketride.mcp_client', 'config': {}},
    ]
    t = _env_task(pipeline={'components': components})
    t.source = 'src'
    t._status = SimpleNamespace(name='', state=engine.TASK_STATE.NONE.value, exitMessage='', completed=False)
    t._launch_args = {}
    t._server = MagicMock(_config={}, next_engine_id=lambda: 1)
    t._is_debugging = lambda: False
    t._task_file_bytes = MagicMock(return_value=b'{}')
    t._send_status_update = AsyncMock()
    t._terminated = AsyncMock()

    class Launched(Exception):
        pass

    t._launcher = MagicMock(isolated=True, task_data_path='/opt/data', start=AsyncMock(side_effect=Launched))
    with pytest.raises(Launched):
        await TaskEngine.start_task(t)

    assert checked == [True]
    spec = t._launcher.start.call_args.args[0]
    assert (spec.hosted, spec.shared_host, spec.custom_nodes) == (True, True, False)
    assert not {'HOME', 'USERPROFILE'} & set(spec.env)
    assert list(_launch_homes_in_tmp_path.iterdir()) == []


#: The services a run below names, as the engine defines them: two work on the server's files (#3508)
_FILE_NODES = {
    'rocketride.webhook': {'capabilities': [], 'path': 'nodes.webhook'},
    'rocketride.filesys': {'capabilities': ['filesystem', 'noremote', 'security', 'nosaas'], 'path': 'nodes.filesys'},
    'rocketride.local_text_output': {
        'capabilities': ['nosaas', 'filesystem', 'security'],
        'path': 'nodes.local_text_output',
    },
}


class _Launched(Exception):
    """What the fake runtime raises when it is asked to start the task."""


async def _start_in(monkeypatch, runtime, provider, *, saas=False, shared=False, served=None):
    """
    Start a run of webhook and ``provider`` on ``runtime``'s kind of launch (its ``isolated``).

    Returns:
        The start's refusal (None when the runtime was asked to start it), and the fake launcher.
    """
    import rocketlib

    import ai.modules.task.task_engine as engine

    monkeypatch.setattr(engine, '_is_saas_engine', lambda: saas)
    monkeypatch.setattr(rocketlib, 'getServiceDefinition', lambda p: _FILE_NODES.get(p.lower()))
    monkeypatch.setattr(engine.node_store, 'served', lambda p: (served or {}).get(p.lower()))
    components = [
        {'id': 'src', 'provider': 'rocketride.webhook'},
        {'id': 'out_1', 'name': 'Report', 'provider': provider, 'input': [{'lane': 'text', 'from': 'src'}]},
    ]
    t = _env_task(pipeline={'schema': 2, 'components': components})
    t.source = 'src'
    t.shared = shared
    t._status = SimpleNamespace(name='', state=engine.TASK_STATE.NONE.value, exitMessage='', completed=False)
    t._launch_args = {}
    t._server = MagicMock(_config={}, next_engine_id=lambda: 1)
    t._is_debugging = lambda: False
    t._task_file_bytes = MagicMock(return_value=b'{}')
    t._send_status_update = AsyncMock()
    t._terminated = AsyncMock()
    t._launcher = MagicMock(
        isolated=runtime.isolated, task_data_path='/opt/data', start=AsyncMock(side_effect=_Launched)
    )
    try:
        await TaskEngine.start_task(t)
    except _Launched:
        return None, t._launcher
    except ValueError as e:
        return str(e), t._launcher
    raise AssertionError('the fake runtime always raises')


@pytest.mark.asyncio
@pytest.mark.parametrize('runtime', [DockerLauncher, K8sLauncher], ids=['docker', 'k8s'])
@pytest.mark.parametrize(
    'provider, served',
    [
        ('rocketride.filesys', None),
        ('rocketride.local_text_output', None),
        # A node EaaS serves is judged by its own definition
        ('rocketride.custom_out', {'rocketride.custom_out': {'capabilities': ['filesystem']}}),
    ],
    ids=['filesys', 'local_text_output', 'served'],
)
@pytest.mark.parametrize('shared', [False, True], ids=['private', 'shared'])
async def test_a_container_or_pod_task_refuses_a_node_that_works_on_the_servers_files(
    monkeypatch, runtime, provider, served, shared
):
    """Refused by name before anything is started: its files would be the task's own, which go with the container
    or the pod. A shared engine's shape still names its nodes. The same run starts under spawn.
    """
    refusal, launcher = await _start_in(monkeypatch, runtime, provider, shared=shared, served=served)

    assert refusal == (
        f'Node "Report" ({provider}) reads or writes files on the server\'s machine, which a task in a container or '
        'a pod cannot reach.'
    )
    launcher.start.assert_not_awaited()

    refusal, launcher = await _start_in(monkeypatch, SubprocessLauncher, provider, shared=shared, served=served)
    assert refusal is None
    launcher.start.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize('runtime', [DockerLauncher, K8sLauncher, SubprocessLauncher], ids=['docker', 'k8s', 'spawn'])
async def test_a_hosted_engine_refuses_such_a_node_in_the_hosted_policys_words_on_every_runtime(monkeypatch, runtime):
    """Both shipped nodes are nosaas: a tenant reads that, never a word about the server's runtime."""
    refusal, launcher = await _start_in(monkeypatch, runtime, 'rocketride.local_text_output', saas=True)

    assert refusal == 'Node "Report" (rocketride.local_text_output) is not available on RocketRide Cloud.'
    launcher.start.assert_not_awaited()


# ---------------------------------------------------------------------------
# filter_subprocess_env — the child inherits an allowlist, never the whole env
# ---------------------------------------------------------------------------


def test_filter_subprocess_env_is_an_allowlist():
    """Engine-tier configuration never reaches pipeline code: only the runtime
    baseline and the settings the task acts on itself pass; no provider key
    does, nor any name of the clients' ROCKETRIDE_* namespace. The OAuth broker and the media
    toolkit's FFmpeg ride the task's command line instead (R427), and the
    engine's AWS identity no longer passes by default (R436). The object store,
    its secret, the public address and the fetch-URL signing key stay with the
    server: a node's files and state go through it (plan 5.7), and so does any
    shared state store.
    """
    env = filter_subprocess_env(
        {
            'PATH': '/usr/bin',
            'HOME': '/home/rocketride',
            'http_proxy': 'http://proxy:3128',
            'PYTHONPATH': '/opt/rocketride/ai',
            'HF_HOME': '/cache/hf',
            'ROCKETRIDE_OPENAI_KEY': 'sk-pipe',
            'RR_STORE_URL': 's3://bucket',
            'RR_STORE_SECRET_KEY': 'store',
            'RR_BASE_URL': 'https://engine.example',
            'RR_SIGNING_KEY': 'sign',
            'RR_OAUTH_BROKER_URL': 'https://broker.example',
            'RR_PROC_PRIVATE': '1',
            'RR_DUMPABLE': '1',
            'RR_POOL_STARTUP_BILLED': '1',
            'AWS_ROLE_ARN': 'arn:aws:iam::1:role/engine',
            'MEDIA_TOOLKIT_FFMPEG': '/opt/ffmpeg',
            'NOTION_API_KEY': 'notion',
            # engine-only: deployment credentials and server-side settings
            'RR_DB_URL': 'postgresql://platform',
            'RR_MASTER_KEY': 'fernet',
            'RR_PARAM_TOKEN_SECRET': 'param-token-secret',
            'RR_IDP_SERVICE_TOKEN': 'jwt',
            'RR_APP_URL': 'https://app.example',
            'ENGINE_API_KEY': 'engine',
            'DATABASE_URL': 'postgresql://other',
            'SLACK_BOT_TOKEN': 'xoxb',
            'RR_REDIS_URL': 'redis://state',
        },
        hosted_or_shared_host=False,
    )
    assert env == {
        'PATH': '/usr/bin',
        'HOME': '/home/rocketride',
        'http_proxy': 'http://proxy:3128',
        'PYTHONPATH': '/opt/rocketride/ai',
        'HF_HOME': '/cache/hf',
        'RR_PROC_PRIVATE': '1',  # tasks must see the opt-in to act on it
        'RR_DUMPABLE': '1',  # and a task's engine the developer's opt-out (R348)
        'RR_POOL_STARTUP_BILLED': '1',  # the operator's pool start-up billing switch reaches the engine (R389)
    }


@pytest.mark.parametrize(
    'name',
    [
        'OPENAI_API_KEY',
        'ELEVENLABS_API_KEY',
        'RIME_API_KEY',
        'NOTION_API_KEY',
        'MEM0_API_KEY',
        'COGNEE_API_KEY',
        'HOTDATA_API_KEY',
        'HOTDATA_WORKSPACE',
        'HOTDATA_DATABASE_ID',
        'LASER_CONNECTION_STRING',
        'XTRACE_API_KEY',
        'XTRACE_ORG_ID',
    ],
)
def test_no_provider_key_reaches_a_task_unless_the_operator_opts_it_in(name):
    """R427: a node's key is its connection's or its config's; the bare names once passed as fallbacks don't."""
    assert filter_subprocess_env({'PATH': '/usr/bin', name: 'engine-key'}, hosted_or_shared_host=False) == {
        'PATH': '/usr/bin'
    }
    opted = filter_subprocess_env(
        {'PATH': '/usr/bin', name: 'engine-key', 'RR_SUBPROCESS_ENV': name}, hosted_or_shared_host=False
    )
    assert opted[name] == 'engine-key'


def test_filter_subprocess_env_no_longer_passes_the_server_settings_or_the_hydradb_names():
    """The OAuth broker and FFmpeg are the server's settings, handed over as flags; the HydraDB node
    reads its key and endpoint from its config (R427). Neither the old nor the new names reach a task.
    """
    env = filter_subprocess_env(
        {
            'PATH': '/usr/bin',
            'HF_HOME': '/cache/hf',
            'RR_OAUTH_BROKER_URL': 'https://broker.example',
            'MEDIA_TOOLKIT_FFMPEG': '/opt/ffmpeg',
            'RR_MEDIA_FFMPEG': '/opt/ffmpeg',
            'RR_MEDIA_FFMPEG_TIMEOUT': '30',
            'HYDRA_DB_BASE_URL': 'https://hydradb.internal',
            'HYDRA_DB_API_KEY': 'hydra',
        },
        hosted_or_shared_host=False,
    )
    assert env == {'PATH': '/usr/bin', 'HF_HOME': '/cache/hf'}


#: The server's settings a task gets only as flags (task_engine CONST_SUBPROCESS_ENV_FLAG_ONLY), with a value each
_FLAG_ONLY = {
    'RR_OAUTH_BROKER_URL': 'https://broker.example',
    'RR_MEDIA_FFMPEG': '/opt/ffmpeg',
    'RR_MEDIA_FFMPEG_TIMEOUT': '30',
}


@pytest.mark.parametrize(
    'opt_in',
    [
        # By exact name
        'RR_OAUTH_BROKER_URL,RR_MEDIA_FFMPEG,RR_MEDIA_FFMPEG_TIMEOUT',
        'rr_oauth_broker_url rr_media_ffmpeg rr_media_ffmpeg_timeout',
        # By wildcard
        'RR_*',
        'RR_MEDIA*',
        '*',
    ],
)
def test_a_self_hosted_opt_in_never_puts_a_flag_only_setting_in_a_tasks_environment(opt_in):
    """R427: the OAuth broker and FFmpeg reach a task as flags only; an operator's opt-in, by exact name or by
    wildcard, never also puts them in its environment, and an unrelated opt-in still passes.
    """
    env = filter_subprocess_env(
        {'PATH': '/usr/bin', 'RR_OTHER': 'x', **_FLAG_ONLY, 'RR_SUBPROCESS_ENV': f'{opt_in} RR_OTHER'},
        hosted_or_shared_host=False,
    )
    assert not set(env) & set(_FLAG_ONLY)
    assert env['RR_OTHER'] == 'x'


_OUTBOUND = {
    'RR_OUTBOUND_PROXY': 'http://ops:pr0xy-S3cret%21@proxy.corp.example:3128',
    'RR_OUTBOUND_CA_FILE': '/etc/rocketride/operator-ca.pem',
}


def test_a_hosted_opt_in_never_puts_a_flag_only_setting_in_a_tasks_environment():
    """R427: by exact name a hosted engine passes none of them either; a wildcard spanning one refuses the start
    (it would have to be narrowed), naming the entry.
    """
    exact = filter_subprocess_env(
        {'PATH': '/usr/bin', **_FLAG_ONLY, 'RR_SUBPROCESS_ENV': ','.join(_FLAG_ONLY)}, hosted_or_shared_host=True
    )
    assert exact == {'PATH': '/usr/bin'}

    with pytest.raises(ValueError, match=r"names 'RR_MEDIA\*'"):
        filter_subprocess_env(
            {'PATH': '/usr/bin', **_FLAG_ONLY, 'RR_SUBPROCESS_ENV': 'RR_MEDIA*'}, hosted_or_shared_host=True
        )


# What a hosted or shared-host engine never passes, per family, kept here rather than read from the code
# (R436 and its review): the engine's cloud identity and the endpoints that hand it out, and its Hugging Face
# tokens with the file one is read from
_HOSTED_NEVER_BY_FAMILY = {
    'aws': [
        'AWS_ACCESS_KEY_ID',
        'AWS_SECRET_ACCESS_KEY',
        'AWS_SESSION_TOKEN',
        'AWS_SECURITY_TOKEN',
        'AWS_PROFILE',
        'AWS_DEFAULT_PROFILE',
        'AWS_SHARED_CREDENTIALS_FILE',
        'AWS_CONFIG_FILE',
        'AWS_ROLE_ARN',
        'AWS_ROLE_SESSION_NAME',
        'AWS_WEB_IDENTITY_TOKEN_FILE',
        'AWS_CONTAINER_CREDENTIALS_FULL_URI',
        'AWS_CONTAINER_CREDENTIALS_RELATIVE_URI',
        'AWS_CONTAINER_AUTHORIZATION_TOKEN',
        'AWS_CONTAINER_AUTHORIZATION_TOKEN_FILE',
        'AWS_EC2_METADATA_SERVICE_ENDPOINT',
        'AWS_EC2_METADATA_SERVICE_ENDPOINT_MODE',
        'AWS_EC2_METADATA_DISABLED',
        'AWS_BEARER_TOKEN_BEDROCK',
        'AWS_REGION',
    ],
    'google': [
        'GOOGLE_APPLICATION_CREDENTIALS',
        'GOOGLE_CLOUD_PROJECT',
        'CLOUDSDK_CONFIG',
        'CLOUDSDK_AUTH_ACCESS_TOKEN_FILE',
        'GCE_METADATA_HOST',
        'GCE_METADATA_IP',
    ],
    'azure': [
        'AZURE_CLIENT_ID',
        'AZURE_CLIENT_SECRET',
        'AZURE_TENANT_ID',
        'AZURE_FEDERATED_TOKEN_FILE',
        'AZURE_CLIENT_CERTIFICATE_PATH',
        'AZURE_USERNAME',
        'AZURE_PASSWORD',
        'MSI_ENDPOINT',
        'MSI_SECRET',
        'IDENTITY_ENDPOINT',
        'IDENTITY_HEADER',
    ],
    'kubernetes': ['KUBERNETES_SERVICE_HOST', 'KUBERNETES_SERVICE_PORT'],
    'hugging face': ['HF_TOKEN', 'HUGGING_FACE_HUB_TOKEN', 'HUGGINGFACE_HUB_TOKEN', 'HF_API_TOKEN', 'HF_TOKEN_PATH'],
}
_HOSTED_NEVER = [name for names in _HOSTED_NEVER_BY_FAMILY.values() for name in names]

#: Each of them with a value, as the engine's environment holds them
_ENGINE_IDENTITY = {name: f'value-of-{name.lower()}' for name in _HOSTED_NEVER}

#: The opt-in forms a hosted or shared-host engine accepts for them: exact names, either case, either separator
_ACCEPTED_OPT_INS = [','.join(_HOSTED_NEVER), ' '.join(name.lower() for name in _HOSTED_NEVER)]

#: The forms it refuses, each with the entry the refusal names: a bare '*', a prefix spanning a family or a
#: name it never passes (the server's own secrets included), and a prefix inside such a family
_REFUSED_OPT_INS = [
    ('*', '*'),
    ('AWS_*', 'AWS_*'),
    ('aws_*', 'AWS_*'),
    ('A*', 'A*'),
    ('RR_*', 'RR_*'),
    ('GOOGLE*', 'GOOGLE*'),
    ('CLOUDSDK_*', 'CLOUDSDK_*'),
    ('GCE_*', 'GCE_*'),
    ('AZURE_*', 'AZURE_*'),
    ('KUBERNETES_*', 'KUBERNETES_*'),
    ('MSI_*', 'MSI_*'),
    ('IDENTITY_*', 'IDENTITY_*'),
    ('HF_*', 'HF_*'),
    ('HUGGING*', 'HUGGING*'),
    ('AWS_S3_*', 'AWS_S3_*'),
    ('PATH, GH_*, AWS_*', 'AWS_*'),
]

#: Five of the server's own secrets (read by the server process only)
_SERVER_SECRETS = {
    'RR_ENCRYPTION_KEY': 'fernet-master',
    'RR_DB_URL': 'postgresql://platform:pw@db/rocketride',
    'RR_STORE_URL': 's3://key:secret@bucket',
    'RR_STORE_SECRET_KEY': 'store-secret',
    'RR_SIGNING_KEY': 'signing-key',
}


@pytest.mark.parametrize('opt_in', _ACCEPTED_OPT_INS)
@pytest.mark.parametrize('family', sorted(_HOSTED_NEVER_BY_FAMILY))
def test_a_hosted_or_shared_host_engine_passes_none_of_a_family_whatever_the_opt_in(family, opt_in):
    """No name of the family passes, opted in by name, upper or lower case, comma or space separated; what
    else the engine passes still does.
    """
    names = _HOSTED_NEVER_BY_FAMILY[family]
    environ = {
        **{name: f'value-of-{name.lower()}' for name in names},
        names[0].lower(): 'lower-case-spelling',
        'HF_HOME': '/cache/hf',
        'PATH': '/usr/bin',
        'RR_SUBPROCESS_ENV': opt_in,
    }
    env = filter_subprocess_env(environ, hosted_or_shared_host=True)

    assert not {name.upper() for name in env} & set(names)
    assert env == {'HF_HOME': '/cache/hf', 'PATH': '/usr/bin'}


@pytest.mark.parametrize(('opt_in', 'entry'), _REFUSED_OPT_INS)
def test_a_hosted_or_shared_host_engine_refuses_a_wide_opt_in_in_words(opt_in, entry):
    """A wildcard it would have to narrow is refused, naming the entry and the setting, never a value."""
    environ = {**_ENGINE_IDENTITY, 'PATH': '/usr/bin', 'RR_SUBPROCESS_ENV': opt_in}

    with pytest.raises(ValueError) as raised:
        filter_subprocess_env(environ, hosted_or_shared_host=True)
    message = str(raised.value)
    assert f"RR_SUBPROCESS_ENV names '{entry}'" in message
    assert 'value-of-' not in message

    # A self-hosted engine takes the same opt-in as before
    filter_subprocess_env(environ, hosted_or_shared_host=False)


#: The vendor tracing and telemetry switches, each with a value, as an engine's environment may hold them
_TRACING = {
    'LANGSMITH_TRACING': 'true',
    'LANGSMITH_API_KEY': 'lsv2-key',
    'LANGSMITH_ENDPOINT': 'https://traces.example',
    'LANGCHAIN_TRACING_V2': 'true',
    'LANGCHAIN_API_KEY': 'ls-key',
    'OTEL_EXPORTER_OTLP_ENDPOINT': 'https://otel.example',
    'OTEL_EXPORTER_OTLP_HEADERS': 'Authorization=Bearer otel-key',
    'MISTRAL_SDK_TELEMETRY': 'dedicated',
    'MISTRAL_OTLP_TRACES_ENDPOINT': 'https://mistral-traces.example',
    'ENABLE_GCS_PYTHON_CLIENT_OTEL_TRACES': 'true',
}

#: The opt-ins that would hand a task one, each with the entry the refusal names
_TRACING_OPT_INS = [
    ('LANGSMITH_TRACING', 'LANGSMITH_TRACING'),
    ('langchain_api_key', 'LANGCHAIN_API_KEY'),
    ('LANGSMITH_*', 'LANGSMITH_*'),
    ('LANG*', 'LANG*'),
    ('OTEL_EXPORTER_OTLP_ENDPOINT', 'OTEL_EXPORTER_OTLP_ENDPOINT'),
    ('OTEL*', 'OTEL*'),
    ('OTEL_EXPORTER_*', 'OTEL_EXPORTER_*'),
    ('MISTRAL_SDK_TELEMETRY', 'MISTRAL_SDK_TELEMETRY'),
    ('MISTRAL_*', 'MISTRAL_*'),
    ('ENABLE_GCS_PYTHON_CLIENT_OTEL_TRACES', 'ENABLE_GCS_PYTHON_CLIENT_OTEL_TRACES'),
    ('ENABLE_*', 'ENABLE_*'),
    ('PATH, GH_*, LANGSMITH_ENDPOINT', 'LANGSMITH_ENDPOINT'),
]


@pytest.mark.parametrize('hosted', [True, False])
def test_no_vendor_tracing_switch_reaches_a_task_by_default(hosted):
    """With no opt-in, no engine passes a tracing or telemetry switch: no default prefix spans one."""
    env = filter_subprocess_env({**_TRACING, 'PATH': '/usr/bin', 'LANG': 'C.UTF-8'}, hosted_or_shared_host=hosted)

    assert env == {'PATH': '/usr/bin', 'LANG': 'C.UTF-8'}


@pytest.mark.parametrize(('opt_in', 'entry'), _TRACING_OPT_INS)
def test_a_hosted_or_shared_host_engine_refuses_a_tracing_opt_in_in_words(opt_in, entry):
    """An opt-in naming a tracing switch, or a prefix spanning or inside one, is refused, naming the entry, never
    a value; a self-hosted engine still takes it, the operator's own choice.
    """
    from ai.modules.task.task_engine import subprocess_env_refusals

    environ = {**_TRACING, 'PATH': '/usr/bin', 'RR_SUBPROCESS_ENV': opt_in}

    with pytest.raises(ValueError) as raised:
        filter_subprocess_env(environ, hosted_or_shared_host=True)
    message = str(raised.value)
    assert f"RR_SUBPROCESS_ENV names '{entry}', a vendor tracing or telemetry switch" in message
    assert not any(value in message for value in _TRACING.values() if len(value) > 4)
    # The server's start asks the same question, in the same words
    assert any(entry in refusal for refusal in subprocess_env_refusals(environ))

    passed = filter_subprocess_env(environ, hosted_or_shared_host=False)
    assert {name for name in passed if name in _TRACING}


def test_a_wide_opt_in_is_refused_once_not_again_as_tracing():
    """'*' and 'A*' already refuse the start as wide opt-ins; the tracing check does not name them a second time."""
    from ai.modules.task.task_engine import subprocess_env_refusals

    refusals = subprocess_env_refusals({**_TRACING, 'RR_SUBPROCESS_ENV': '*, A*'})

    assert len(refusals) == 2
    assert not any('tracing' in refusal for refusal in refusals)


def test_an_opt_in_near_but_outside_the_tracing_switches_is_taken():
    """A name that only shares a stem with one (LANG passes by default, GH_TOKEN by name) refuses nothing."""
    environ = {'LANG': 'C.UTF-8', 'GH_TOKEN': 'gh-token', 'RR_SUBPROCESS_ENV': 'GH_TOKEN, LANGUAGE'}

    env = filter_subprocess_env(environ, hosted_or_shared_host=True)

    assert env == {'LANG': 'C.UTF-8', 'GH_TOKEN': 'gh-token'}


def test_a_hosted_task_gets_no_tracing_switch_even_past_the_refusal():
    """The filter itself holds them back on a hosted or shared-host engine, whatever reaches it."""
    import ai.modules.task.task_engine as engine

    environ = {**_TRACING, 'PATH': '/usr/bin', 'RR_SUBPROCESS_ENV': ','.join(_TRACING)}

    assert engine._passing_subprocess_env(environ, hosted_or_shared_host=True) == {'PATH': '/usr/bin'}


@pytest.mark.asyncio
@pytest.mark.parametrize('opt_in', _ACCEPTED_OPT_INS)
@pytest.mark.parametrize(('saas', 'shared_host'), [(True, True), (True, False), (False, True)])
async def test_the_task_of_a_hosted_or_shared_host_engine_gets_none_of_the_engines_identity(
    monkeypatch, opt_in, saas, shared_host
):
    """Through the environment a start builds: a hosted engine, and separately a task on the engine's host,
    gets none of the names even when the operator opted every one in. The signal is the one that puts
    --hosted / --shared-host on the task's argv, not a variable.
    """
    import ai.modules.task.task_engine as engine

    for name, value in _ENGINE_IDENTITY.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv('RR_SUBPROCESS_ENV', opt_in)
    monkeypatch.setenv('HF_HOME', '/cache/hf')
    monkeypatch.setattr(engine, '_is_saas_engine', lambda: saas)
    t = _env_task()
    t._shares_host = lambda: shared_host

    env = await _build_env(t)

    assert not {name.upper() for name in env} & set(_HOSTED_NEVER)
    assert env['HF_HOME'] == '/cache/hf'


@pytest.mark.asyncio
@pytest.mark.parametrize(('opt_in', 'entry'), _REFUSED_OPT_INS)
async def test_a_hosted_engines_start_fails_on_a_wide_opt_in(monkeypatch, opt_in, entry):
    """The refusal surfaces where the engine builds the task's environment, so the start fails naming it."""
    import ai.modules.task.task_engine as engine

    monkeypatch.setenv('RR_SUBPROCESS_ENV', opt_in)
    monkeypatch.setattr(engine, '_is_saas_engine', lambda: True)
    t = _env_task()

    with pytest.raises(ValueError, match=re.escape(f"RR_SUBPROCESS_ENV names '{entry}'")):
        await _build_env(t)


@pytest.mark.asyncio
@pytest.mark.parametrize(('saas', 'shared_host'), [(True, True), (True, False), (False, True)])
async def test_a_hosted_or_shared_host_task_gets_no_token_file_and_no_implicit_token(monkeypatch, saas, shared_host):
    """M1: HF_HOME still passes, HF_TOKEN_PATH never does, and huggingface_hub is told to attach no token it finds
    by itself (HF_HUB_DISABLE_IMPLICIT_TOKEN=1), whatever the engine's own value or the opt-in.
    """
    import ai.modules.task.task_engine as engine

    monkeypatch.setenv('HF_HOME', '/cache/hf')
    monkeypatch.setenv('HF_TOKEN_PATH', '/run/secrets/hf-token')
    monkeypatch.setenv('HF_HUB_DISABLE_IMPLICIT_TOKEN', '0')
    monkeypatch.setenv('RR_SUBPROCESS_ENV', 'HF_TOKEN_PATH')
    monkeypatch.setattr(engine, '_is_saas_engine', lambda: saas)
    t = _env_task()
    t._shares_host = lambda: shared_host

    env = await _build_env(t)

    assert env['HF_HOME'] == '/cache/hf'
    assert 'HF_TOKEN_PATH' not in {name.upper() for name in env}
    assert env['HF_HUB_DISABLE_IMPLICIT_TOKEN'] == '1'


@pytest.mark.asyncio
async def test_a_self_hosted_task_keeps_its_token_file_and_no_implicit_token_is_forced(monkeypatch):
    """Neither hosted nor on the engine's host: HF_TOKEN_PATH passes as before, and the switch is not set."""
    import ai.modules.task.task_engine as engine

    monkeypatch.setenv('HF_HOME', '/cache/hf')
    monkeypatch.setenv('HF_TOKEN_PATH', '/home/me/.hf-token')
    monkeypatch.delenv('HF_HUB_DISABLE_IMPLICIT_TOKEN', raising=False)
    monkeypatch.delenv('RR_SUBPROCESS_ENV', raising=False)
    monkeypatch.setattr(engine, '_is_saas_engine', lambda: False)
    t = _env_task()
    t._shares_host = lambda: False

    env = await _build_env(t)

    assert env['HF_HOME'] == '/cache/hf'
    assert env['HF_TOKEN_PATH'] == '/home/me/.hf-token'
    assert 'HF_HUB_DISABLE_IMPLICIT_TOKEN' not in env


@pytest.mark.asyncio
async def test_a_self_hosted_engines_task_gets_its_identity_only_by_opt_in(monkeypatch):
    """Neither hosted nor on the engine's host: the AWS names and Hugging Face tokens pass when opted in by exact
    name, and only then (R436's rule for a self-hosted engine).
    """
    import ai.modules.task.task_engine as engine

    opted = _HOSTED_NEVER_BY_FAMILY['aws'] + [
        'HF_TOKEN',
        'HUGGING_FACE_HUB_TOKEN',
        'HUGGINGFACE_HUB_TOKEN',
        'HF_API_TOKEN',
    ]
    for name in opted:
        monkeypatch.setenv(name, _ENGINE_IDENTITY[name])
    monkeypatch.setattr(engine, '_is_saas_engine', lambda: False)
    t = _env_task()
    t._shares_host = lambda: False

    monkeypatch.delenv('RR_SUBPROCESS_ENV', raising=False)
    env = await _build_env(t)
    assert not {name.upper() for name in env} & set(opted)

    monkeypatch.setenv('RR_SUBPROCESS_ENV', ','.join(opted))
    env = await _build_env(t)
    assert {name: env[name] for name in opted} == {name: _ENGINE_IDENTITY[name] for name in opted}


def test_a_self_hosted_engine_passes_aws_and_hf_tokens_only_by_opt_in():
    """No AWS_* name passes by default (AWS_REGION included); HF_HOME still does, HF_TOKEN does not."""
    environ = {'AWS_REGION': 'eu-west-1', 'AWS_ROLE_ARN': 'arn', 'HF_HOME': '/cache/hf', 'HF_TOKEN': 'hf-token'}

    assert filter_subprocess_env(environ, hosted_or_shared_host=False) == {'HF_HOME': '/cache/hf'}
    assert filter_subprocess_env({**environ, 'RR_SUBPROCESS_ENV': 'AWS_REGION'}, hosted_or_shared_host=False) == {
        'AWS_REGION': 'eu-west-1',
        'HF_HOME': '/cache/hf',
    }
    assert filter_subprocess_env({**environ, 'RR_SUBPROCESS_ENV': 'AWS_*,HF_TOKEN'}, hosted_or_shared_host=False) == {
        'AWS_REGION': 'eu-west-1',
        'AWS_ROLE_ARN': 'arn',
        'HF_HOME': '/cache/hf',
        'HF_TOKEN': 'hf-token',
    }
    # An opt-in prefix passes the token too: the operator asked for it
    opted = filter_subprocess_env({**environ, 'RR_SUBPROCESS_ENV': 'HF_*'}, hosted_or_shared_host=False)
    assert opted['HF_TOKEN'] == 'hf-token'


@pytest.mark.parametrize(
    ('hosted', 'opt_in'),
    [
        (False, ','.join(_SERVER_SECRETS)),
        (False, ' '.join(name.lower() for name in _SERVER_SECRETS)),
        (False, 'RR_*'),
        (False, '*'),
        (True, ','.join(_SERVER_SECRETS)),
        (True, ''),
    ],
)
def test_the_servers_own_secrets_never_reach_a_task_in_any_edition(hosted, opt_in):
    """M3: the server's master key, database, object store and signing key stay with it, opted in by name, by
    'RR_*' or by a bare '*' (a hosted engine refuses the last two outright).
    """
    environ = {**_SERVER_SECRETS, 'PATH': '/usr/bin', 'RR_SUBPROCESS_ENV': opt_in}
    env = filter_subprocess_env(environ, hosted_or_shared_host=hosted)

    assert not {name.upper() for name in env} & set(_SERVER_SECRETS)
    assert env['PATH'] == '/usr/bin'


# Names a prefix admits that look like a secret, and the known settings that only seem to
_SECRET_SHAPED = [
    'HUGGINGFACE_API_KEY',
    'HF_AUTH_TOKEN',
    'NVIDIA_API_KEY',
    'UV_INDEX_FOO_PASSWORD',
    'UV_PUBLISH_TOKEN',
    'UV_PUBLISH_PASSWORD',
    'PIP_PASSWD',
    'TORCH_HUB_CREDENTIALS',
    'PYTHON_SECRET',
]
_NOT_SECRETS = [
    'TOKENIZERS_PARALLELISM',
    'PIP_KEYRING_PROVIDER',
    'UV_KEYRING_PROVIDER',
    'PYTHON_KEYRING_BACKEND',
    'TIKTOKEN_CACHE_DIR',
    'XDG_SESSION_TYPE',
    'HF_HOME',
    'CUDA_VISIBLE_DEVICES',
    'UV_PUBLISH_USERNAME',
]


def test_a_hosted_engine_drops_a_prefixed_name_that_looks_like_a_secret():
    """M2: admitted only by a prefix (a default one or an opt-in one), a secret-shaped name stays with a hosted
    or shared-host engine; a known non-secret and a name the operator opted in exactly still pass.
    """
    environ = {name: 'x' for name in _SECRET_SHAPED + _NOT_SECRETS}
    environ.update({'GH_TOKEN': 'ghp', 'GH_HOST': 'github.example', 'SLACK_BOT_TOKEN': 'xoxb'})
    environ['RR_SUBPROCESS_ENV'] = 'GH_*,SLACK_BOT_TOKEN'

    env = filter_subprocess_env(environ, hosted_or_shared_host=True)

    # XDG_SESSION_TYPE is no secret, but no operator's XDG_* name passes there: the launch gets a home of its own
    assert set(env) == set(_NOT_SECRETS) - {'XDG_SESSION_TYPE'} | {'GH_HOST', 'SLACK_BOT_TOKEN'}

    # A self-hosted engine passes them all, as before
    assert set(filter_subprocess_env(environ, hosted_or_shared_host=False)) == set(environ) - {'RR_SUBPROCESS_ENV'}


#: Every URL-valued name a credential can ride in, one spelled lower-case as the POSIX proxies often are
_URL_NAMES = [
    'PIP_INDEX_URL',
    'PIP_EXTRA_INDEX_URL',
    'PIP_FIND_LINKS',
    'PIP_PROXY',
    'UV_INDEX_URL',
    'UV_EXTRA_INDEX_URL',
    'UV_DEFAULT_INDEX',
    'UV_INDEX',
    'UV_FIND_LINKS',
    'UV_PYTHON_INSTALL_MIRROR',
    'UV_PYPY_INSTALL_MIRROR',
    'UV_PUBLISH_URL',
    'UV_PUBLISH_CHECK_URL',
    'HTTP_PROXY',
    'https_proxy',
    'ALL_PROXY',
    'ftp_proxy',
]

#: Values with userinfo, each with a password nobody may see in a refusal ('hunter2')
_CREDENTIALED_URLS = [
    'https://user:hunter2@pypi.example/simple',
    'https://pypi.example/simple https://hunter2@private.example/simple',
    'public=https://pypi.example/simple private=https://u:hunter2@private.example/simple',
    'user:hunter2@proxy.example:3128',
    # A password holding a raw '/', '?' or '#', which a lenient parser reads past
    'http://u:hunter2/a?b#c@host/',
    'http://u:hun/ter2@host/simple',
    'http://u:hun?ter2@host/simple',
    'http://u:hun#ter2@host/simple',
    # Lists joined by commas, with and without spaces, uv's name= entries among them
    'https://pypi.example/simple,https://u:hunter2@private.example/simple',
    'https://pypi.example/simple, private=https://u:hunter2@private.example/simple',
    'private=u:hunter2@proxy.example:3128,https://pypi.example/simple',
    # An '@' in a path cannot be told from one ending userinfo: refused too (a path writes it %40)
    'https://pypi.example/simple/@hunter2',
]

#: Values without userinfo
_PLAIN_URLS = [
    'https://pypi.example/simple',
    'http://proxy.example:3128',
    'proxy.example:3128',
    'https://pypi.example/simple https://private.example/simple',
    'public=https://pypi.example/simple,private=https://private.example/simple',
    'https://pypi.example/simple/%40scope',
    '',
]


@pytest.mark.parametrize('value', _CREDENTIALED_URLS)
def test_a_url_with_userinfo_anywhere_after_its_scheme_carries_it(value):
    """2: an '@' anywhere after an item's scheme (or in a scheme-less item) counts, whatever the password holds."""
    from ai.modules.task.task_engine import _carries_userinfo

    assert _carries_userinfo(value) is True


@pytest.mark.parametrize('value', _PLAIN_URLS)
def test_a_url_without_userinfo_does_not_carry_it(value):
    """2: no '@' after any item's scheme: no userinfo, a percent-encoded one included."""
    from ai.modules.task.task_engine import _carries_userinfo

    assert _carries_userinfo(value) is False


@pytest.mark.parametrize('name', _URL_NAMES)
@pytest.mark.parametrize('value', _CREDENTIALED_URLS)
def test_a_hosted_engine_refuses_a_task_whose_index_or_proxy_carries_credentials(name, value):
    """2: dropping it would send pip and uv to the public index (dependency confusion with a private extra index) or
    out without the proxy, so a hosted or shared-host engine refuses the start in words, naming the variable as
    spelled and never its value. A self-hosted engine passes it as before.
    """
    environ = {name: value, 'PATH': '/usr/bin'}

    with pytest.raises(ValueError) as raised:
        filter_subprocess_env(environ, hosted_or_shared_host=True)
    message = str(raised.value)
    assert message.startswith(f'{name} holds a URL with a user name or password in it')
    assert 'hunter2' not in message and 'example' not in message

    assert filter_subprocess_env(environ, hosted_or_shared_host=False)[name] == value


#: Variables a default name or prefix passes whose value may be a URL, outside CONST_SUBPROCESS_ENV_URL_NAMES
_OTHER_URL_VALUED = ['PIP_CONSTRAINT', 'PIP_REQUIREMENT', 'UV_CONSTRAINT', 'UV_OVERRIDE', 'HF_ENDPOINT']


@pytest.mark.parametrize('name', _URL_NAMES + _OTHER_URL_VALUED)
@pytest.mark.parametrize('value', _PLAIN_URLS)
def test_a_hosted_engine_passes_an_index_or_proxy_without_credentials(name, value):
    """2: without userinfo the variable passes on every engine, by the default names and prefixes alone (no
    RR_SUBPROCESS_ENV), so a refusal or a drop of a plain URL fails here.
    """
    from ai.modules.task.task_engine import CONST_SUBPROCESS_ENV_NAMES, CONST_SUBPROCESS_ENV_PREFIXES

    assert name.upper() in CONST_SUBPROCESS_ENV_NAMES or name.upper().startswith(CONST_SUBPROCESS_ENV_PREFIXES)
    environ = {name: value, 'PATH': '/usr/bin'}

    assert filter_subprocess_env(environ, hosted_or_shared_host=True) == environ
    assert filter_subprocess_env(environ, hosted_or_shared_host=False) == environ


@pytest.mark.parametrize('name', _OTHER_URL_VALUED + ['TORCH_REGISTRY_URL', 'nltk_mirror'])
@pytest.mark.parametrize(
    'value',
    [
        'https://user:hunter2@private.example/c.txt',
        'https://hunter2@private.example/c.txt',
        'git+ssh://git:hunter2@git.example/repo.git',
        'https://pypi.example/simple, https://u:hunter2@private.example/simple',
        'mirror=https://u:hunter2@private.example/simple',
    ],
)
def test_a_hosted_engine_refuses_a_credentialed_url_in_any_variable_it_would_pass(name, value):
    """M3: whatever its name, a variable the task would get whose value holds scheme://user[:password]@ in any item
    refuses a hosted or shared-host start in words naming it, never its value; a self-hosted engine passes it.
    """
    from ai.modules.task.task_engine import CONST_SUBPROCESS_ENV_URL_NAMES, subprocess_env_refusals

    assert name.upper() not in CONST_SUBPROCESS_ENV_URL_NAMES
    environ = {name: value, 'PATH': '/usr/bin'}

    with pytest.raises(ValueError) as raised:
        filter_subprocess_env(environ, hosted_or_shared_host=True)
    message = str(raised.value)
    assert message.startswith(f'{name} holds a URL with a user name or password in it')
    assert 'hunter2' not in message and 'example' not in message
    # The server's boot asks the same question, with the same words
    assert subprocess_env_refusals(environ) == [message]

    assert filter_subprocess_env(environ, hosted_or_shared_host=False)[name] == value


@pytest.mark.parametrize(
    ('name', 'value', 'passed'),
    [
        # An '@' with no scheme in a variable that is no URL-valued name: an address, not userinfo
        ('TORCH_ADMIN_EMAIL', 'ops@corp.example', True),
        ('NLTK_NOTE', 'see https://docs.example/a and write to ops@corp.example', True),
        # A credentialed URL in a variable the task never gets: nothing reaches it, nothing to refuse
        ('SOME_SERVICE_URL', 'https://u:hunter2@private.example/', False),
        ('RR_DB_URL', 'postgresql://u:hunter2@db.example/rr', False),
        ('ROCKETRIDE_REGISTRY_URL', 'https://u:hunter2@private.example/simple', False),
    ],
)
def test_a_hosted_engine_refuses_no_address_and_no_variable_it_drops(name, value, passed):
    """M3: only a URL's userinfo in a variable the task would get counts (or any '@' in a URL-valued name)."""
    environ = {name: value, 'PATH': '/usr/bin'}

    assert (name in filter_subprocess_env(environ, hosted_or_shared_host=True)) is passed


@pytest.mark.parametrize('name', ['ROCKETRIDE_DB_DSN', 'ROCKETRIDE_DB_DSNS', 'ROCKETRIDE_DB_RESOLVE_ERROR'])
def test_a_stale_inherited_database_value_refuses_neither_boot_nor_start(name):
    """A database value the engine inherited is removed before any task gets it (_build_subprocess_env), so the
    credentialed-URL check passes over it as that removal does: it refuses neither the hosted server's boot nor a
    task's start. A credentialed URL in a name that DOES reach the task still refuses, naming only that name.
    """
    from ai.modules.task.task_engine import CONST_SUBPROCESS_ENV_DB_SCRUBBED, subprocess_env_refusals

    assert name in CONST_SUBPROCESS_ENV_DB_SCRUBBED
    stale = {name: 'postgresql://app:hunter2@db.example/rr', 'PATH': '/usr/bin'}

    # Boot and start: nothing refused
    assert subprocess_env_refusals(stale) == []
    filter_subprocess_env(stale, hosted_or_shared_host=True)

    # A name the task does get still refuses, and the message names it alone
    reaching = {**stale, 'HF_ENDPOINT': 'https://u:hunter2@private.example/simple'}
    with pytest.raises(ValueError) as raised:
        filter_subprocess_env(reaching, hosted_or_shared_host=True)
    message = str(raised.value)
    assert message.startswith('HF_ENDPOINT holds a URL with a user name or password in it')
    assert name not in message and 'hunter2' not in message
    assert subprocess_env_refusals(reaching) == [message]


@pytest.mark.asyncio
async def test_a_stale_inherited_database_value_never_reaches_a_hosted_task(monkeypatch):
    """The start the check now lets through still hands the task none of the inherited database values."""
    import ai.modules.task.task_engine as engine
    from ai.modules.task.task_engine import CONST_SUBPROCESS_ENV_DB_SCRUBBED

    for name in CONST_SUBPROCESS_ENV_DB_SCRUBBED:
        monkeypatch.setenv(name, 'postgresql://app:hunter2@db.example/rr')
    monkeypatch.setattr(engine, '_is_saas_engine', lambda: True)

    env = await _build_env(_env_task())  # no DB nodes

    assert not CONST_SUBPROCESS_ENV_DB_SCRUBBED & set(env)


def test_the_refusal_names_every_credentialed_variable_and_every_wide_opt_in_at_once():
    """1, 2: one message, so one fix covers the list; the opt-in's entries first, then the variables."""
    environ = {
        'RR_SUBPROCESS_ENV': 'AWS_*,HF_*',
        'PIP_EXTRA_INDEX_URL': 'https://u:hunter2@private.example/simple',
        'HTTPS_PROXY': 'http://u:hunter2@proxy.example:3128',
    }

    with pytest.raises(ValueError) as raised:
        filter_subprocess_env(environ, hosted_or_shared_host=True)
    message = str(raised.value)
    order = [
        message.index("RR_SUBPROCESS_ENV names 'AWS_*'"),
        message.index("RR_SUBPROCESS_ENV names 'HF_*'"),
        message.index('PIP_EXTRA_INDEX_URL holds a URL'),
        message.index('HTTPS_PROXY holds a URL'),
    ]
    assert order == sorted(order)
    assert 'hunter2' not in message


def test_pip_trusted_host_is_no_url():
    """2: PIP_TRUSTED_HOST is a host list, not a URL: it is never read for userinfo."""
    from ai.modules.task.task_engine import CONST_SUBPROCESS_ENV_URL_NAMES

    assert 'PIP_TRUSTED_HOST' not in CONST_SUBPROCESS_ENV_URL_NAMES
    environ = {'PIP_TRUSTED_HOST': 'user@host.example'}
    assert filter_subprocess_env(environ, hosted_or_shared_host=True) == environ


@pytest.mark.parametrize(
    'name',
    [
        # A part that starts with a secret word
        'TORCH_AUTHORIZATION',
        'TORCH_AUTHKEY',
        'TORCH_SECRETKEYBASE',
        'NVIDIA_AUTHKEY',
        'TORCH_TOKENFILE',
        # ... a secret word followed by digits
        'TORCH_OPENAI_KEY2',
        'TORCH_OPENAI_TOKEN1',
        'TORCH_DB_PASSWORD2',
        # ... or a part that ends with one
        'TORCH_OPENAIKEY',
        'TORCH_DBPASSWORD',
        'TORCH_DISCORD_BOTTOKEN',
        'TORCH_AZURE_ACCOUNTKEY',
    ],
)
def test_a_part_that_starts_or_ends_with_a_secret_word_is_a_secret(name):
    """M2: a prefix-admitted name (TORCH_ and NVIDIA_ are default prefixes) with a part that starts or ends with
    a secret word stays with a hosted engine; a self-hosted one passes it. The whole-part rule let every one of
    them through, and the starts-with rule before it the last four.
    """
    from ai.modules.task.task_engine import _looks_like_a_secret

    assert _looks_like_a_secret(name) is True
    environ = {name: 'x', 'PATH': '/usr/bin'}
    assert filter_subprocess_env(environ, hosted_or_shared_host=True) == {'PATH': '/usr/bin'}
    assert filter_subprocess_env(environ, hosted_or_shared_host=False) == environ


def test_a_known_setting_the_secret_rule_catches_passes_by_its_name(monkeypatch):
    """M2: each of CONST_SUBPROCESS_ENV_NOT_SECRETS is a name the rule itself would hold back (KEYRING starts with
    KEY, TOKENIZERS with TOKEN, TIKTOKEN ends with TOKEN), and a hosted engine passes it by that list alone.
    """
    import ai.modules.task.task_engine as engine

    names = sorted(engine.CONST_SUBPROCESS_ENV_NOT_SECRETS)
    assert names == [
        'PIP_KEYRING_PROVIDER',
        'PYTHON_KEYRING_BACKEND',
        'TIKTOKEN_CACHE_DIR',
        'TOKENIZERS_PARALLELISM',
        'UV_KEYRING_PROVIDER',
    ]
    environ = {name: 'x' for name in names}
    assert filter_subprocess_env(environ, hosted_or_shared_host=True) == environ

    # The rule lives in ai.common.secret_names (the MCP child's environment uses it too), so its list is patched there
    import ai.common.secret_names as secret_names

    monkeypatch.setattr(secret_names, 'CONST_SUBPROCESS_ENV_NOT_SECRETS', frozenset())
    assert all(engine._looks_like_a_secret(name) for name in names)
    assert filter_subprocess_env(environ, hosted_or_shared_host=True) == {}


@pytest.mark.parametrize('name', ['KEYBOARD_LAYOUT', 'AUTHOR_NAME', 'KEYSPACE_NAME', 'PASSTHROUGH_MODE'])
def test_an_operator_passes_a_name_the_secret_rule_catches_by_opting_it_in_by_name(name):
    """M2: a part that starts with a secret word (KEYBOARD, AUTHOR, KEYSPACE, PASSTHROUGH) is held back on a hosted
    engine when only an opt-in prefix admits it; opted in by its exact name, it passes there.
    """
    prefix = name.split('_', 1)[0] + '_*'

    environ = {name: 'x', 'RR_SUBPROCESS_ENV': prefix}
    assert filter_subprocess_env(environ, hosted_or_shared_host=True) == {}
    assert filter_subprocess_env(environ, hosted_or_shared_host=False) == {name: 'x'}

    environ = {name: 'x', 'RR_SUBPROCESS_ENV': name}
    assert filter_subprocess_env(environ, hosted_or_shared_host=True) == {name: 'x'}


@pytest.mark.parametrize('name', ['PIP_CONFIG_FILE', 'UV_CONFIG_FILE'])
def test_a_hosted_engine_passes_no_pip_or_uv_configuration_file(name):
    """L5: a pip.conf or uv.toml the engine names may hold a credentialed index no check reads, so a hosted or
    shared-host task never gets the variable, even opted in by name; a self-hosted one gets it as before.
    """
    environ = {name: '/etc/pip.conf', 'PATH': '/usr/bin'}

    assert filter_subprocess_env({**environ, 'RR_SUBPROCESS_ENV': name}, hosted_or_shared_host=True) == {
        'PATH': '/usr/bin'
    }
    assert filter_subprocess_env(environ, hosted_or_shared_host=False) == environ


@pytest.mark.parametrize(
    'name',
    [
        'HF_AUTH_TOKEN',
        'NVIDIA_API_KEY',
        'UV_PUBLISH_TOKEN',
        'X_PASSWORD',
        'X_PASS',
        'X_PWD',
        'X_CREDS',
        'X_APIKEYS',
        'X_SECRETS',
        'X_AUTHTOKEN',
        'X_ACCESSKEY',
        'X_PRIVATEKEY',
        'X_CLIENTSECRET',
        'x_auth',
    ],
)
def test_a_part_that_is_a_secret_word_is_dropped_on_a_hosted_engine(name):
    """4: a prefix-admitted name with a whole part that is a secret word stays with a hosted engine; a self-hosted one
    passes it.
    """
    from ai.modules.task.task_engine import _looks_like_a_secret

    assert _looks_like_a_secret(name.upper()) is True
    environ = {name: 'x', 'RR_SUBPROCESS_ENV': 'X_*'}
    assert filter_subprocess_env(environ, hosted_or_shared_host=True) == {}
    assert filter_subprocess_env(environ, hosted_or_shared_host=False) == {name: 'x'}


def test_an_engine_that_cannot_read_its_account_capabilities_counts_as_hosted(monkeypatch):
    """L5: _is_saas_engine fails closed, so a tenant's task never gets the self-hosted rules by an error."""
    import ai.account
    import ai.modules.task.task_engine as engine

    def unreadable(_self):
        raise RuntimeError('the provider is broken')

    monkeypatch.setattr(engine, 'startup_args', lambda: [])
    monkeypatch.setattr(type(ai.account.account), 'capabilities', property(unreadable))
    assert engine._is_saas_engine() is True

    monkeypatch.setattr(type(ai.account.account), 'capabilities', ())
    assert engine._is_saas_engine() is False


def test_filter_subprocess_env_no_longer_passes_the_exa_or_crustdata_key():
    """The Exa and Crustdata keys are Agent Connections connections' (R290): neither bare name reaches an engine."""
    env = filter_subprocess_env(
        {'PATH': '/usr/bin', 'EXA_API_KEY': 'exa', 'CRUSTDATA_API_KEY': 'crust'}, hosted_or_shared_host=False
    )
    assert env == {'PATH': '/usr/bin'}


def test_filter_subprocess_env_opt_in_names_and_prefixes():
    """RR_SUBPROCESS_ENV adds exact names and '*'-suffixed prefixes, separated
    by commas or spaces. The knob itself is operator-tier (RR_*) and is not
    handed to the child.
    """
    env = filter_subprocess_env(
        {
            'RR_SUBPROCESS_ENV': 'SLACK_BOT_TOKEN, gh_*',
            'SLACK_BOT_TOKEN': 'xoxb',
            'GH_TOKEN': 'ghp',
            'GH_HOST': 'github.example',
            'RR_MASTER_KEY': 'fernet',
        },
        hosted_or_shared_host=False,
    )
    assert env == {
        'SLACK_BOT_TOKEN': 'xoxb',
        'GH_TOKEN': 'ghp',
        'GH_HOST': 'github.example',
    }


def test_filter_subprocess_env_ignores_an_opt_in_in_the_clients_namespace():
    """ROCKETRIDE_* is the clients' namespace, not the server's settings,
    so an opt-in spelled there must have no effect (and the name itself passes no more than any other there).
    """
    env = filter_subprocess_env(
        {'ROCKETRIDE_SUBPROCESS_ENV': '*', 'RR_MASTER_KEY': 'fernet', 'PATH': '/usr/bin'}, hosted_or_shared_host=False
    )
    assert env == {'PATH': '/usr/bin'}


def test_filter_subprocess_env_star_passes_everything_but_the_clients_namespace():
    """A bare '*' is the explicit opt-out back to full inheritance, but for the clients' ROCKETRIDE_* namespace."""
    src = {'RR_SUBPROCESS_ENV': '*', 'RR_MASTER_KEY': 'fernet', 'PATH': '/usr/bin'}
    assert filter_subprocess_env({**src, 'ROCKETRIDE_URI': 'http://x'}, hosted_or_shared_host=False) == src


def test_filter_subprocess_env_passes_the_mocks_and_not_the_servers_own_keys():
    """RR_MOCK is handed to every engine by name; the server's API key and its
    MCP credential are RR_* names the allowlist never passes.
    """
    env = filter_subprocess_env(
        {
            'RR_MOCK': '/mocks',
            'RR_APIKEY': 'server-key',
            'RR_MCP_ENGINE_AUTH': 'mcp-key',
            'RR_MCP_ENGINE_URI': 'wss://engine',
        },
        hosted_or_shared_host=False,
    )
    assert env == {'RR_MOCK': '/mocks'}


_OPT_INS = ['', 'RR_*', '*', 'ROCKETRIDE_*']


@pytest.mark.parametrize(
    'opt_in',
    _OPT_INS
    + ['RR_DATACORE_GRANT_KEY,RR_DB_BROKER_TOKEN,RR_DB_BROKER_URL,ROCKETRIDE_DB_BROKER_TOKEN,ROCKETRIDE_DB_BROKER_URL'],
)
def test_no_opt_in_forwards_a_datacore_credential(opt_in):
    """The datacore grant key mints a grant for ANY tenant and the broker
    token is the provisioner's bearer (rocketride-saas #975): no operator
    opt-in hands either to pipeline code. The broker's retired ROCKETRIDE_
    spellings are kept out too, though the server refuses to start with
    them: a process started without that check must not pass them on.
    """
    secrets = {
        'RR_DATACORE_GRANT_KEY',
        'RR_DB_BROKER_TOKEN',
        'RR_DB_BROKER_URL',
        'ROCKETRIDE_DB_BROKER_TOKEN',
        'ROCKETRIDE_DB_BROKER_URL',
    }
    env = filter_subprocess_env(
        {
            'RR_DATACORE_GRANT_KEY': 'grant-key',
            'RR_DB_BROKER_TOKEN': 'broker-token',
            'RR_DB_BROKER_URL': 'https://user:pass@broker.example/provision',
            'ROCKETRIDE_DB_BROKER_TOKEN': 'broker-token',
            'ROCKETRIDE_DB_BROKER_URL': 'https://broker.example/provision',
            'rocketride_db_broker_token': 'broker-token',
            'ROCKETRIDE_X': '1',
            'RR_OTHER': 'x',
            'RR_SUBPROCESS_ENV': opt_in,
        },
        hosted_or_shared_host=False,
    )
    assert not {name.upper() for name in env} & secrets
    # Nor does any other name of the clients' namespace, whatever the opt-in
    assert 'ROCKETRIDE_X' not in env
    # What the opt-in asked for beyond them still passes
    assert ('RR_OTHER' in env) == (opt_in in ('RR_*', '*'))


@pytest.mark.parametrize('opt_in', _OPT_INS + ['RR_APIKEY,RR_MCP_ENGINE_AUTH'])
def test_no_opt_in_forwards_the_servers_own_credentials(opt_in):
    """The server's API key and its MCP credential are what a client presents
    to this server: no operator opt-in hands either to pipeline code, a bare
    '*' included.
    """
    env = filter_subprocess_env(
        {
            'RR_APIKEY': 'server-key',
            'rr_apikey': 'server-key',
            'RR_MCP_ENGINE_AUTH': 'mcp-key',
            'RR_OTHER': 'x',
            'PATH': '/usr/bin',
            'RR_SUBPROCESS_ENV': opt_in,
        },
        hosted_or_shared_host=False,
    )
    assert not {name.upper() for name in env} & {'RR_APIKEY', 'RR_MCP_ENGINE_AUTH'}
    assert env.get('PATH') == '/usr/bin'
    # What the opt-in asked for beyond the two still passes
    assert ('RR_OTHER' in env) == (opt_in in ('RR_*', '*'))


def test_param_token_secret_stays_out_of_subprocess():
    """The child never gets the deployment's parameter-token secret: it is the server's own."""
    env = filter_subprocess_env(
        {'PATH': '/usr/bin', 'RR_PARAM_TOKEN_SECRET': 'param-token-secret'}, hosted_or_shared_host=False
    )
    assert env == {'PATH': '/usr/bin'}


def test_filter_subprocess_env_matches_names_case_insensitively():
    """Windows env names are case-insensitive; the child sees the original spelling."""
    env = filter_subprocess_env(
        {'Path': 'C:\\Windows', 'SystemRoot': 'C:\\Windows', 'Rr_Master_Key': 'fernet'}, hosted_or_shared_host=False
    )
    assert env == {'Path': 'C:\\Windows', 'SystemRoot': 'C:\\Windows'}


@pytest.mark.asyncio
async def test_subprocess_env_drops_engine_credentials(monkeypatch):
    """The built env is the allowlisted view of os.environ: deployment
    credentials stay in the engine, and so does the clients' namespace.
    """
    monkeypatch.setenv('RR_MASTER_KEY', 'fernet')
    monkeypatch.setenv('RR_DB_URL', 'postgresql://platform')
    monkeypatch.setenv('ROCKETRIDE_OPENAI_KEY', 'sk-pipe')
    monkeypatch.setenv('PATH', '/usr/bin')
    monkeypatch.delenv('RR_SUBPROCESS_ENV', raising=False)
    # A self-hosted engine, which passed the namespace before
    import ai.modules.task.task_engine as engine

    monkeypatch.setattr(engine, '_is_saas_engine', lambda: False)

    env = await _build_env(_env_task())  # no DB nodes

    assert 'RR_MASTER_KEY' not in env
    assert 'RR_DB_URL' not in env
    assert 'ROCKETRIDE_OPENAI_KEY' not in env
    assert env['PATH'] == '/usr/bin'


# ---------------------------------------------------------------------------
# _runs_own_source / _metrics_identity — who a self-driven engine's run is billed to
# ---------------------------------------------------------------------------


def test_a_private_listeners_run_is_busy_and_billed_to_its_owner(monkeypatch):
    """A private listener engine runs its own source: 1.5 s of CPU with no request in flight is billed to its owner.

    The engine's metrics are built as ``start_task`` builds them: ``own_source``
    from ``_runs_own_source`` and the identity from ``_metrics_identity``.
    After service-up one sample measures 1500 ms with no request in flight;
    at 0.001 tokens per ms the owner (user-1, team-1, org-1) is debited 1.5
    tokens of ``cpu_utilization``.
    """
    from ai.modules.task import task_engine, task_metrics

    t = _task(pipeline={'schema': 2, 'components': [{'id': 'src-id', 'provider': 'telegram'}]})
    t.self_driven = True
    t.app_id = ''
    import rocketlib

    monkeypatch.setattr(rocketlib, 'getServiceDefinition', lambda provider: None, raising=False)
    monkeypatch.setattr(
        task_engine.node_store,
        'served',
        lambda provider: {'sourceKind': 'listener'} if provider == 'telegram' else None,
    )
    own_source = TaskEngine._runs_own_source(t)
    assert own_source is True

    fake_psutil = MagicMock()
    fake_psutil.cpu_count = MagicMock(return_value=4)
    monkeypatch.setattr(task_metrics, 'psutil', fake_psutil)
    debit = AsyncMock(return_value=True)
    account = MagicMock(apply_debit=debit)
    account.get_billing_rates.return_value = {'cpu_compute': 0.001}
    monkeypatch.setitem(sys.modules, 'ai.account', MagicMock(account=account))
    status = SimpleNamespace(
        metrics=SimpleNamespace(
            cpu_percent=0.0,
            cpu_memory_mb=0.0,
            gpu_memory_mb=0.0,
            gpu_percent=None,
            peak_cpu_percent=0.0,
            peak_cpu_memory_mb=0.0,
            peak_gpu_memory_mb=0.0,
            avg_cpu_percent=0.0,
            avg_cpu_memory_mb=0.0,
            avg_gpu_memory_mb=0.0,
        ),
        tokens=SimpleNamespace(
            cpu_utilization=0.0, cpu_memory=0.0, gpu_memory=0.0, gpu_inference=0.0, custom={}, total=0.0
        ),
    )
    metrics = task_metrics.TaskMetrics(
        pid=1234,
        task_status=status,
        own_pipes=True,
        own_source=own_source,
        **TaskEngine._metrics_identity(t),
    )
    metrics.set_service_up(True)
    metrics._sample_cpu_ms = 1500.0
    metrics._accumulate_sample(0.25)  # no request in flight
    asyncio.run(metrics._report_to_billing_system())

    lines = {call.kwargs['description']: call.kwargs for call in debit.await_args_list}
    assert lines['cpu_utilization']['amount'] == pytest.approx(1.5)
    assert (lines['cpu_utilization']['org_id'], lines['cpu_utilization']['user_id']) == ('org-1', 'user-1')
    assert lines['cpu_utilization']['team_id'] == 'team-1'


# ---------------------------------------------------------------------------
# _accumulate_analytics — run analytics in the status body
# ---------------------------------------------------------------------------


def _analytics_task():
    """A task with a REAL status model and fresh analytics state."""
    from rocketride import TASK_STATUS

    t = _task(status=TASK_STATUS())
    t._an_open_by_pipe = {}
    t._an_component_open = {}
    t._an_idle_total = 0.0
    t._an_idle_longest = 0.0
    t._an_idle_longest_at = 0.0
    t._an_idle_since = 0.0
    return t


def test_analytics_interleaved_pipes_correlate_by_pipe():
    """
    The pipe id is the correlation key: BEGIN[parse]:0, BEGIN[parse]:32,
    END[parse]:0, END[parse]:32 must yield two DISTINCT durations — a
    component-keyed accumulator would clobber pipe 0's begin with pipe 32's.
    """
    t = _analytics_task()
    t0 = 1_000.0

    TaskEngine._accumulate_analytics(t, 'begin', 0, 'parse', ['a.txt'], {'eventTime': t0, 'logSeq': 100})
    TaskEngine._accumulate_analytics(t, 'begin', 32, 'parse', ['b.txt'], {'eventTime': t0 + 0.5, 'logSeq': 101})
    TaskEngine._accumulate_analytics(t, 'end', 0, 'parse', ['a.txt'], {'eventTime': t0 + 1.0})
    TaskEngine._accumulate_analytics(t, 'end', 32, 'parse', ['b.txt'], {'eventTime': t0 + 3.0})

    docs = t._status.slowestDocs
    assert [(d.name, d.elapsed, d.beginSeq) for d in docs] == [('b.txt', 2.5, 101), ('a.txt', 1.0, 100)]
    assert t._status.completionSeconds == 3.5
    # Correlation state fully consumed.
    assert t._an_open_by_pipe == {}


def test_analytics_component_stats_key_by_pipe_and_reenter():
    """Enter/leave pairs interleave across pipes and reenter within one."""
    t = _analytics_task()
    t0 = 2_000.0

    # Interleaved across pipes: each leave must pair with ITS pipe's enter.
    TaskEngine._accumulate_analytics(t, 'enter', 0, 'parse', [], {'eventTime': t0})
    TaskEngine._accumulate_analytics(t, 'enter', 32, 'parse', [], {'eventTime': t0 + 1.0})
    TaskEngine._accumulate_analytics(t, 'leave', 0, 'parse', [], {'eventTime': t0 + 2.0})
    TaskEngine._accumulate_analytics(t, 'leave', 32, 'parse', [], {'eventTime': t0 + 2.5})

    stat = t._status.componentStats['parse']
    assert stat.calls == 2
    assert stat.totalSeconds == 3.5  # 2.0 + 1.5
    assert stat.maxSeconds == 2.0

    # Reentrancy within ONE pipe: LIFO within the (pipe, component) stack.
    TaskEngine._accumulate_analytics(t, 'enter', 0, 'llm', [], {'eventTime': t0})
    TaskEngine._accumulate_analytics(t, 'enter', 0, 'llm', [], {'eventTime': t0 + 1.0})
    TaskEngine._accumulate_analytics(t, 'leave', 0, 'llm', [], {'eventTime': t0 + 1.5})
    TaskEngine._accumulate_analytics(t, 'leave', 0, 'llm', [], {'eventTime': t0 + 4.0})
    llm = t._status.componentStats['llm']
    assert llm.calls == 2
    assert llm.totalSeconds == 4.5  # inner 0.5 + outer 4.0
    assert llm.maxSeconds == 4.0


def test_analytics_slowest_list_bounded_and_sorted():
    """The slowest list keeps the configured cap, slowest first."""
    from ai.constants import CONST_ANALYTICS_SLOWEST_DOCS

    t = _analytics_task()
    for i in range(CONST_ANALYTICS_SLOWEST_DOCS + 5):
        TaskEngine._accumulate_analytics(t, 'begin', i, 'p', [f'doc-{i}'], {'eventTime': 100.0, 'logSeq': i})
        TaskEngine._accumulate_analytics(t, 'end', i, 'p', [], {'eventTime': 100.0 + float(i + 1)})

    docs = t._status.slowestDocs
    assert len(docs) == CONST_ANALYTICS_SLOWEST_DOCS
    elapsed = [d.elapsed for d in docs]
    assert elapsed == sorted(elapsed, reverse=True)
    # The fastest completions fell off the bounded list.
    assert min(elapsed) > 1.0


def test_analytics_reset_clears_state():
    """_reset_status clears analytics fields AND correlation state."""
    t = _analytics_task()
    t.info = {}
    TaskEngine._accumulate_analytics(t, 'begin', 0, 'p', ['x'], {'eventTime': 1.0, 'logSeq': 1})
    TaskEngine._accumulate_analytics(t, 'enter', 0, 'p', [], {'eventTime': 1.0})
    TaskEngine._accumulate_analytics(t, 'leave', 0, 'p', [], {'eventTime': 2.0})
    TaskEngine._accumulate_analytics(t, 'end', 0, 'p', [], {'eventTime': 3.0})
    assert t._status.componentStats and t._status.slowestDocs

    TaskEngine._reset_status(t)
    assert t._status.componentStats == {}
    assert t._status.slowestDocs == []
    assert t._status.completionSeconds == 0.0
    assert t._an_open_by_pipe == {} and t._an_component_open == {}


def test_analytics_idle_between_completions():
    """
    Pipe-unused time: quiet stretches BETWEEN completions accumulate (total
    + longest + when the longest began); overlapping completions never
    count as quiet. All published numbers are server-computed.
    """
    t = _analytics_task()
    t0 = 3_000.0

    # First completion — nothing before it counts (never went quiet).
    TaskEngine._accumulate_analytics(t, 'begin', 0, 'p', ['a'], {'eventTime': t0, 'logSeq': 1})
    TaskEngine._accumulate_analytics(t, 'end', 0, 'p', [], {'eventTime': t0 + 1.0})
    assert t._an_idle_since == t0 + 1.0
    assert t._status.idleSeconds == 0.0

    # 4s quiet closes at the next begin; the marker clears while busy. The
    # longest stretch remembers WHEN it began.
    TaskEngine._accumulate_analytics(t, 'begin', 0, 'p', ['b'], {'eventTime': t0 + 5.0, 'logSeq': 2})
    assert t._status.idleSeconds == 4.0
    assert t._status.idleLongestSeconds == 4.0
    assert t._status.idleLongestAt == t0 + 1.0
    assert t._an_idle_since == 0.0

    # Overlap: pipe 1 begins before pipe 0 ends — no quiet in between.
    TaskEngine._accumulate_analytics(t, 'begin', 1, 'p', ['c'], {'eventTime': t0 + 6.0, 'logSeq': 3})
    TaskEngine._accumulate_analytics(t, 'end', 0, 'p', [], {'eventTime': t0 + 7.0})
    assert t._an_idle_since == 0.0  # pipe 1 still busy
    TaskEngine._accumulate_analytics(t, 'end', 1, 'p', [], {'eventTime': t0 + 8.0})
    assert t._an_idle_since == t0 + 8.0

    # A shorter 1s gap grows the total but not the longest (or its stamp).
    TaskEngine._accumulate_analytics(t, 'begin', 0, 'p', ['d'], {'eventTime': t0 + 9.0, 'logSeq': 4})
    assert t._status.idleSeconds == 5.0
    assert t._status.idleLongestSeconds == 4.0
    assert t._status.idleLongestAt == t0 + 1.0


def test_analytics_idle_refresh_extends_open_stretch():
    """
    The periodic publish path folds the STILL-OPEN quiet stretch into the
    status: total grows, and once the open stretch beats the recorded
    longest it becomes the longest — with ITS start as the stamp. Trace
    events never arrive during silence, so this is what keeps a quiet
    pipe's numbers current.
    """
    t = _analytics_task()
    t0 = 4_000.0

    # One closed 2s gap, then quiet from t0+5.
    TaskEngine._accumulate_analytics(t, 'begin', 0, 'p', ['a'], {'eventTime': t0, 'logSeq': 1})
    TaskEngine._accumulate_analytics(t, 'end', 0, 'p', [], {'eventTime': t0 + 1.0})
    TaskEngine._accumulate_analytics(t, 'begin', 0, 'p', ['b'], {'eventTime': t0 + 3.0, 'logSeq': 2})
    TaskEngine._accumulate_analytics(t, 'end', 0, 'p', [], {'eventTime': t0 + 5.0})

    # 1s into the silence: total extends, closed 2s gap is still longest.
    TaskEngine._refresh_idle_status(t, t0 + 6.0)
    assert t._status.idleSeconds == 3.0
    assert t._status.idleLongestSeconds == 2.0
    assert t._status.idleLongestAt == t0 + 1.0

    # 10s in: the open stretch is now the longest, stamped at ITS start.
    TaskEngine._refresh_idle_status(t, t0 + 15.0)
    assert t._status.idleSeconds == 12.0
    assert t._status.idleLongestSeconds == 10.0
    assert t._status.idleLongestAt == t0 + 5.0

    # The provisional publishes never double-count: closing the gap at the
    # next begin lands on the same numbers a fresh reader would compute.
    TaskEngine._accumulate_analytics(t, 'begin', 0, 'p', ['c'], {'eventTime': t0 + 20.0, 'logSeq': 3})
    assert t._status.idleSeconds == 17.0
    assert t._status.idleLongestSeconds == 15.0
    assert t._status.idleLongestAt == t0 + 5.0

    # While busy, refresh republishes the closed totals unchanged.
    TaskEngine._refresh_idle_status(t, t0 + 60.0)
    assert t._status.idleSeconds == 17.0


def test_analytics_idle_reset():
    """_reset_status clears the pipe-unused counters with the rest."""
    t = _analytics_task()
    t.info = {}
    TaskEngine._accumulate_analytics(t, 'begin', 0, 'p', ['a'], {'eventTime': 1.0, 'logSeq': 1})
    TaskEngine._accumulate_analytics(t, 'end', 0, 'p', [], {'eventTime': 2.0})
    TaskEngine._accumulate_analytics(t, 'begin', 0, 'p', ['b'], {'eventTime': 5.0, 'logSeq': 2})
    TaskEngine._accumulate_analytics(t, 'end', 0, 'p', [], {'eventTime': 6.0})
    assert t._status.idleSeconds == 3.0 and t._an_idle_since == 6.0

    TaskEngine._reset_status(t)
    assert t._status.idleSeconds == 0.0
    assert t._status.idleLongestSeconds == 0.0
    assert t._status.idleLongestAt == 0.0
    assert t._an_idle_total == 0.0 and t._an_idle_since == 0.0


# ---------------------------------------------------------------------------
# cap_trace_payload — the 1MB trace/flow payload clamp
# ---------------------------------------------------------------------------


def test_task_rejects_unknown_run_classifications():
    """run_kind/trigger are a CLOSED vocabulary, validated at construction.

    Both gate storage anchors, run-log scoping, and run ownership — a
    value outside the vocabulary must fail before it can pick a scope.
    ('' trigger is the interactive-dev spelling and stays valid.)
    """
    from unittest.mock import MagicMock

    common = dict(
        server=MagicMock(),
        id='t-1',
        project_id='p-1',
        source='s-1',
        engine_key='enginehash:u-1',
        address='acme.p-1.s-1',
        pipeline={},
    )
    with pytest.raises(ValueError, match='run_kind'):
        TaskEngine(**common, run_kind='prod')
    with pytest.raises(ValueError, match='trigger'):
        TaskEngine(**common, trigger='cron')


def _starting_task(launcher):
    """An engine about to start on ``launcher``, with what start_task and stop_task read; its end sets the final state."""
    t = _env_task(pipeline={'schema': 2, 'components': [{'id': 'src', 'provider': 'rocketride.tools'}]})
    t.source = 'src'
    t._status = SimpleNamespace(name='', state=TASK_STATE.NONE.value, exitMessage='', completed=False)
    t._launch_args = {}
    t._server = MagicMock(_config={}, next_engine_id=lambda: 1)
    t._is_debugging = lambda: False
    t._task_file_bytes = MagicMock(return_value=b'{}')
    t._send_status_update = AsyncMock()
    t._terminated = AsyncMock(side_effect=lambda: setattr(t._status, 'state', TASK_STATE.CANCELLED.value))
    t._termination_lock = asyncio.Lock()
    t._stop_count = 0
    t._handed_over = False
    t._launcher = launcher
    return t


@pytest.mark.asyncio
async def test_a_start_reads_starting_before_it_waits_for_anything():
    """The server's stop sweeps the engines that read STARTING, so a start may not wait for anything before (#4532)."""
    reached = asyncio.Event()

    async def start_that_never_returns(spec):
        reached.set()
        await asyncio.Event().wait()

    t = _starting_task(MagicMock(task_data_path='/opt/data', start=start_that_never_returns))
    t.state = EngineState.NEW
    states = []
    async with _running_start(t) as start:
        # One turn of the loop: the start runs up to the first thing it waits for
        await asyncio.sleep(0)
        states.append(t.state)
        await _reach_or_join(reached, start)
    assert states == [EngineState.STARTING]


@pytest.mark.asyncio
async def test_a_stop_while_the_start_builds_the_environment_ends_the_start(monkeypatch):
    """A stop that lands while start_task builds the child's environment finds no
    process yet; the start then ends through _terminated() instead of
    launching the engine.
    """
    t = _starting_task(MagicMock(task_data_path='/opt/data', start=AsyncMock()))

    async def build_while_stopping():
        t._stop_reason = 'user'  # what stop_task records when it arrives now
        return {'PATH': '/usr/bin'}

    t._build_subprocess_env = build_while_stopping

    with pytest.raises(RuntimeError, match='stopped before it started'):
        await TaskEngine.start_task(t)
    t._launcher.start.assert_not_awaited()
    t._terminated.assert_awaited()


@pytest.mark.asyncio
async def test_a_new_start_forgets_that_the_last_stop_waited_for_no_billing():
    """A restart stops the task at once and starts it again: a user's stop of the new run waits for its reading."""
    from ai.modules.task.types import TaskError

    t = _starting_task(MagicMock(task_data_path='/opt/data', start=AsyncMock(side_effect=OSError('no runtime'))))
    t._signal_at_once = True
    with pytest.raises(TaskError, match='could not be launched'):
        await TaskEngine.start_task(t)
    assert t._signal_at_once is False


@pytest.mark.asyncio
async def test_a_start_the_servers_stop_cut_short_says_that_the_server_is_stopping():
    """The caller, and the scheduler that records refusals, tell the server's stop from any other end (#4532)."""

    async def start_while_stopping(spec):
        t._stop_reason = 'shutdown'  # what stop_task records when it arrives now
        return MagicMock()

    t = _starting_task(MagicMock(task_data_path='/opt/data', start=start_while_stopping))
    with pytest.raises(TaskError) as cut:
        await TaskEngine.start_task(t)
    assert (cut.value.code, cut.value.reason) == (TaskError.ENGINE_UNAVAILABLE, 'shutdown')


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'self_driven, launched, start, may_have_run',
    [(True, True, True, True), (False, True, True, False), (True, False, True, False), (True, True, False, False)],
    ids=['a scan launched', 'a request source', 'a scan not launched yet', 'a request that waited'],
)
async def test_a_start_the_servers_stop_ended_says_when_its_source_may_have_worked(
    self_driven, launched, start, may_have_run
):
    """A source that runs by itself works before the engine reads running: a caller may not take it for never run."""
    t = _starting_task(MagicMock(task_data_path='/opt/data'))
    t._status.state, t._ended_stop, t._stop_reason = TASK_STATE.CANCELLED.value, ('shutdown',), 'shutdown'
    t.self_driven, t._launch = self_driven, MagicMock() if launched else None
    with pytest.raises(TaskError) as waited:
        await TaskEngine.wait_for_running(t, start=start)
    assert waited.value.wire_fields() == {'reason': 'shutdown', **({'mayHaveRun': True} if may_have_run else {})}
    assert ('may have run in part' in str(waited.value)) is may_have_run
    if start:
        assert t._stopped_before_start().wire_fields() == waited.value.wire_fields()


@pytest.mark.asyncio
async def test_a_start_cut_short_after_the_hand_over_may_have_worked_and_the_next_one_starts_afresh(monkeypatch):
    """The runtime's start waits on after it started the task; a restart's own hand-over counts, not the last run's."""
    for hands_over, self_driven, fields in ((True, True, {'mayHaveRun': True}), (False, True, {}), (True, False, {})):
        reached = asyncio.Event()

        async def start_that_waits_on(spec):
            if hands_over:
                spec.hand_over()
            reached.set()
            await asyncio.Event().wait()

        launcher = MagicMock(task_data_path='/opt/data', start=start_that_waits_on)
        cut = await _fields_of_a_start_the_server_cut(launcher, reached, monkeypatch, self_driven=self_driven)
        assert cut == fields

    t = _starting_task(MagicMock(task_data_path='/opt/data', start=AsyncMock(side_effect=OSError(2, 'no engine'))))
    t._handed_over = True  # the last run's
    with pytest.raises(TaskError, match='could not be launched'):
        await TaskEngine.start_task(t)
    assert t._handed_over is False


@pytest.mark.asyncio
@pytest.mark.parametrize('ended_by, code', [('shutdown', TaskError.ENGINE_UNAVAILABLE), (None, TaskError.STOPPED)])
async def test_a_wait_for_running_tells_the_servers_stop_from_an_end_before_it(ended_by, code):
    """An engine that ended by itself just before the server's stop reads as stopped, whatever stop came after."""
    t = _starting_task(MagicMock(task_data_path='/opt/data'))
    t._status.state = TASK_STATE.CANCELLED.value
    t._stop_reason = 'shutdown'
    t._ended_stop = (ended_by,)
    with pytest.raises(TaskError) as ended:
        await TaskEngine.wait_for_running(t, start=True)
    assert ended.value.code == code


@pytest.mark.asyncio
async def test_a_stop_while_the_runtime_starts_the_task_ends_it(monkeypatch):
    """A stop that lands while the runtime starts the task finds no launch
    yet; the start then ends the task it was given and goes through
    _terminated() instead of leaving it running.
    """
    launch = MagicMock()

    async def start_while_stopping(spec):
        t._stop_reason = 'user'  # what stop_task records when it arrives now
        return launch

    t = _starting_task(MagicMock(task_data_path='/opt/data', start=start_while_stopping))

    with pytest.raises(RuntimeError, match='stopped before it started'):
        await TaskEngine.start_task(t)
    assert t._launch is launch
    launch.kill.assert_called_once()
    t._terminated.assert_awaited()


@pytest.mark.asyncio
async def test_a_start_cancelled_while_the_runtime_starts_the_task_ends_its_run(monkeypatch):
    """A start withdrawn part way (the server stopping) still goes through _terminated() before it ends cancelled.

    Nothing else would end it: it would stay STARTING for good, and a stop that arrived meanwhile would wait for
    an end that never comes.
    """
    # A start whose runtime never comes back with the task
    reached = asyncio.Event()

    async def start_that_never_returns(spec):
        """The runtime starting the task, held until the start is cancelled."""
        reached.set()
        await asyncio.Event().wait()

    t = _starting_task(MagicMock(task_data_path='/opt/data', start=start_that_never_returns))

    # The start is cancelled while the runtime starts the task: the run is ended, then the cancellation goes on.
    # A start that never gets there is joined, its own error raised
    start = asyncio.ensure_future(TaskEngine.start_task(t))
    await _reach_or_join(reached, start)
    start.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(start, timeout=5)
    t._terminated.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_start_cancelled_as_the_runtime_brings_the_task_ends_that_task():
    """The runtime's start comes back with the task just as the start is cancelled (the server stopping) (#3503).

    The launch is the engine's to kill, as its own, and its teardown gives back what the launch holds: a pod, a
    container, or a task file with its secrets and a port. Dropped, it would run on.
    """
    launch = MagicMock(returncode=None)
    start = None

    async def start_cancelled_as_it_returns(spec):
        """The runtime has started the task; the cancel lands before start_task reads what it brought."""
        asyncio.get_running_loop().call_soon(start.cancel)
        return launch

    t = _starting_task(MagicMock(task_data_path='/opt/data', start=start_cancelled_as_it_returns))
    start = asyncio.ensure_future(TaskEngine.start_task(t))
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(start, timeout=5)
    assert t._launch is launch
    assert t._process_killed
    launch.kill.assert_called_once_with()
    t._terminated.assert_awaited_once()


async def _until_let(let_end, ended):
    """Wait until the test lets it end: ``ended`` gets 'done', or 'cut short' when a cancel came first (#3503)."""
    try:
        await let_end.wait()
    except asyncio.CancelledError:
        ended.append('cut short')
        raise
    ended.append('done')


def _start_that_ends_when_let(reached, let_end, ended, brings=None):
    """
    A runtime's start of the task: it runs until cancelled, then removes what it made, which ends once ``let_end`` is
    set (#3503).

    Args:
        reached: Set once the start runs.
        let_end: Lets the removal end.
        ended: Gets 'done' when the removal ended, 'cut short' when a second cancel came first.
        brings: The task the start brings once the removal ended, as a start that had started it just then; None
            ends the start by the cancel.

    Returns:
        The start, for the launcher's ``start``.
    """

    async def start(spec):
        try:
            reached.set()
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await _until_let(let_end, ended)
            if brings is not None:
                return brings
            raise

    return start


@contextlib.asynccontextmanager
async def _joined(work, let_end=None):
    """``work`` in a task of its own; on the way out what it waits for is let end, and the task joined."""
    task = asyncio.ensure_future(work)
    try:
        yield task
    finally:
        if let_end is not None:
            let_end.set()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def _running_start(t, let_end=None):
    """start_task of ``t`` in a task of its own, joined on the way out (``_joined``)."""
    return _joined(TaskEngine.start_task(t), let_end)


@pytest.mark.asyncio
async def test_a_start_cancelled_while_its_failed_run_tears_down_lets_the_teardown_finish():
    """The server's stop cancels a listener restart whose run a user's stop is ending: its run log still closes (#4532)."""
    tearing_down, let_end, teardown = asyncio.Event(), asyncio.Event(), []

    async def tear_down():
        """The run's teardown, held until the test lets it end."""
        tearing_down.set()
        await _until_let(let_end, teardown)

    t = _starting_task(MagicMock(task_data_path='/opt/data', start=AsyncMock(side_effect=RuntimeError('no image'))))
    t._terminated = tear_down
    async with _running_start(t, let_end) as start:
        await _reach_or_join(tearing_down, start)
        start.cancel()
        for _ in range(5):
            await asyncio.sleep(0)
        assert not start.done() and teardown == []
        let_end.set()
        with pytest.raises(RuntimeError, match='no image'):
            await asyncio.wait_for(start, timeout=5)
    assert teardown == ['done']


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'fails, cancelled, reason, outcome, recorded',
    [
        (True, False, 'shutdown', 'error', None),
        (True, True, 'shutdown', 'error', None),
        (False, False, 'shutdown', 'interrupted', 'shutdown'),
        (False, True, 'shutdown', 'interrupted', 'shutdown'),
        (True, False, 'user', 'cancelled', 'user'),
    ],
    ids=[
        'it had failed',
        'it had failed, its caller is cancelled too',
        'the stop cut it short',
        'the stop cancels its caller too',
        'it had failed, a user stops it',
    ],
)
async def test_a_start_that_had_failed_as_the_servers_stop_came_is_recorded_as_a_failure(
    fails, cancelled, reason, outcome, recorded, monkeypatch
):
    """The stop comes while the runtime undoes its start: the run's record gives the reason the start's error gives (#4532)."""
    monkeypatch.setattr('ai.modules.task.task_engine.warning', MagicMock())
    said = []
    undoing, let_end, run_log = asyncio.Event(), asyncio.Event(), MagicMock(end_run=AsyncMock())

    async def start_that_is_undone(spec):
        try:
            if fails:
                raise RuntimeError('no image')
            undoing.set()
            await asyncio.Event().wait()
        finally:
            undoing.set()
            await finish_through_cancels(let_end.wait())

    t = _starting_task(MagicMock(task_data_path='/opt/data', start=start_that_is_undone))
    # Its end is the real one
    ending = vars(_ending_task(1, was_running=False))
    vars(t).update({name: value for name, value in ending.items() if name not in vars(t)}, _status=ending['_status'])
    t._terminated = lambda: TaskEngine._terminated(t)
    t._server.broadcast_server_event = AsyncMock()
    t.debug_message = said.append
    t._run_logs = {'dev.user-1.acme.proj-test.src-id': run_log}
    async with _running_start(t, let_end) as start:
        await _reach_or_join(undoing, start)
        stop = asyncio.ensure_future(TaskEngine.stop_task(t, reason=reason))
        while t._stop_reason is None and not stop.done():
            await asyncio.sleep(0)
        # The server's exit may close the open run logs before the runtime is done: this one writes its own end
        run_log.mark_ending.assert_called_once()
        if cancelled:
            start.cancel()
        let_end.set()
        (error, _) = await asyncio.wait_for(asyncio.gather(start, stop, return_exceptions=True), timeout=5)
    if cancelled:
        assert isinstance(error, asyncio.CancelledError)
    else:
        assert ('no image' if fails else 'server is stopping') in str(error)
    run_log.end_run.assert_awaited_once()
    assert run_log.end_run.await_args.args[0] == outcome
    assert run_log.end_run.await_args.kwargs['reason'] == recorded == t._stop_reason
    assert t._status.status == ('Stopped' if recorded else 'Failed to start')
    # The server's log names the fault even when the caller only sees its cancel
    assert any('no image' in line for line in said) is fails


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'stopping, ended, stopped_by, recorded',
    [
        (True, False, None, 'shutdown'),
        (False, False, None, None),
        (True, True, None, None),
        (True, False, 'user', 'user'),
    ],
    ids=['the server stops', 'the server runs on', 'the run had ended', 'a user had stopped it'],
)
async def test_a_start_cancelled_once_its_engine_runs_gives_the_servers_stop_as_the_reason(
    stopping, ended, stopped_by, recorded, monkeypatch
):
    """stop_starts leaves an engine that runs; the end of the open calls may still cancel its start (#4532)."""
    telling, read = asyncio.Event(), []

    async def tell_forever(*args, **kwargs):
        telling.set()
        await asyncio.Event().wait()

    async def ended_now():
        read.append(t._stop_reason)

    monkeypatch.setattr(TaskEngine, 'TaskDbgStdio', lambda **kwargs: SimpleNamespace(connect=AsyncMock()))
    t = _starting_task(MagicMock(task_data_path='/opt/data', start=AsyncMock(return_value=MagicMock())))
    t._server.is_stopping = lambda: stopping
    t._forward_task_event, t._terminated = tell_forever, ended_now
    t._status_update_loop = AsyncMock()
    async with _running_start(t) as start:
        await _reach_or_join(telling, start)
        t.state, t._terminated_called, t._stop_reason = EngineState.RUNNING, ended, stopped_by
        start.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(start, timeout=5)
    # What the teardown reads, for the status, the run log and the end event alike
    assert read == [recorded]


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', [RuntimeError('the pipe is closed'), BrokenPipeError(32, 'the pipe is closed')])
@pytest.mark.parametrize('reason', ['shutdown', 'user', None])
async def test_a_start_that_fails_after_its_launch_gives_the_servers_stop_as_the_reason(reason, failure, monkeypatch):
    """The stop signals what was launched, so a failure after it is taken for the stop's own work (#4532)."""
    monkeypatch.setattr('ai.modules.task.task_engine.warning', MagicMock())
    before = []

    async def cut_off():
        before.append(t._failed_by_itself)
        t._stop_reason = reason  # what stop_task records when it arrives now
        raise failure

    monkeypatch.setattr(TaskEngine, 'TaskDbgStdio', lambda **kwargs: SimpleNamespace(connect=cut_off))
    t = _starting_task(MagicMock(task_data_path='/opt/data', start=AsyncMock(return_value=MagicMock())))
    t.self_driven = True
    # The server stops, but no stop was recorded for this start: its failure is its own
    t._server.is_stopping = lambda: True
    t._failed_by_itself = True  # the last run's
    with pytest.raises(RuntimeError) as ended:
        await TaskEngine.start_task(t)
    assert before == [False] and t._failed_by_itself is False
    if reason == 'shutdown':
        assert (ended.value.code, ended.value.reason) == (TaskError.ENGINE_UNAVAILABLE, 'shutdown')
        assert ended.value.wire_fields() == {'reason': 'shutdown', 'mayHaveRun': True}
    elif isinstance(failure, OSError):
        assert ended.value.code == TaskError.ENGINE_START_FAILED
    else:
        assert ended.value is failure


@pytest.mark.asyncio
async def test_a_start_cancelled_while_a_stop_has_the_runtime_remove_what_it_made_lets_that_finish(monkeypatch):
    """A stop cancelled the runtime's start, and the server then cancels the start itself (#3503).

    The runtime's start is not cancelled a second time: that would cut short the removal of what it made in a runtime
    that does not guard its own (this fake), and the Job or the container would stay until the next start's sweep.
    """
    monkeypatch.setattr('ai.modules.task.task_engine.CONST_STOP_WAIT_TIMEOUT', 0.05)
    monkeypatch.setattr('ai.modules.task.task_engine.warning', MagicMock())
    reached, let_remove, removal = asyncio.Event(), asyncio.Event(), []
    t = _starting_task(
        MagicMock(task_data_path='/opt/data', start=_start_that_ends_when_let(reached, let_remove, removal))
    )
    async with _running_start(t, let_remove) as start:
        await _reach_or_join(reached, start)
        await asyncio.wait_for(TaskEngine.stop_task(t, reason='user'), timeout=5)
        start.cancel()
        for _ in range(5):
            await asyncio.sleep(0)
        # The start waits for the removal
        assert not start.done() and removal == []
        let_remove.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(start, timeout=5)
    assert removal == ['done']
    t._terminated.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize('brings_the_task', [False, True], ids=['removes what it made', 'brings the task'])
async def test_a_start_cancelled_twice_waits_for_the_runtime_start_it_cancelled(brings_the_task):
    """The server's shutdown cancels a listener restart's start twice: stop_listener_restarts, then the cancel of
    every pending task (#3503).

    The second cancel does not cut short the wait for the runtime's start, which still removes what it made: the run
    ends only once that start has ended, and a launch it brings then is killed instead of dropped.
    """
    reached, let_end, ended = asyncio.Event(), asyncio.Event(), []
    launch = MagicMock(returncode=None)
    runtime_start = _start_that_ends_when_let(reached, let_end, ended, brings=launch if brings_the_task else None)
    t = _starting_task(MagicMock(task_data_path='/opt/data', start=runtime_start))
    async with _running_start(t, let_end) as start:
        await _reach_or_join(reached, start)
        for _ in range(2):
            start.cancel()
            for _ in range(5):
                await asyncio.sleep(0)
        # Still waiting for the runtime's start: the run has not ended
        assert not start.done() and t._launching is not None
        t._terminated.assert_not_awaited()
        let_end.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(start, timeout=5)
    assert ended == ['done']
    t._terminated.assert_awaited_once()
    if brings_the_task:
        assert t._launch is launch and t._process_killed
        launch.kill.assert_called_once_with()


async def _stop_while_starting(launcher, reached, monkeypatch):
    """
    Start an engine on ``launcher`` and stop it once ``reached`` says the runtime is starting the task (#3503).

    The stop's bound is 5 s, not its 30: a stop that can only wait for the start to come back gives up, and the engine
    is left running. A shorter bound would fail on a host that is only busy.

    Returns:
        The engine.
    """
    monkeypatch.setattr('ai.modules.task.task_engine.CONST_STOP_WAIT_TIMEOUT', 5.0)
    monkeypatch.setattr('ai.modules.task.task_engine.warning', MagicMock())
    t = _starting_task(launcher)
    async with _running_start(t) as start:
        await _reach_or_join(reached, start)
        await asyncio.wait_for(TaskEngine.stop_task(t, reason='user'), timeout=10)
        assert not t.left_running
        with pytest.raises(RuntimeError, match='stopped before it started'):
            await asyncio.wait_for(start, timeout=5)
    t._terminated.assert_awaited_once()
    return t


async def _fields_of_a_start_the_server_cut(launcher, reached, monkeypatch, *, self_driven=True):
    """
    Start a scan's engine on ``launcher``, and have the server's stop end it once ``reached`` is set (#4532).

    Returns:
        The wire fields of the start's error beside its ``reason``, which says the server's stop ended it.
    """
    monkeypatch.setattr('ai.modules.task.task_engine.warning', MagicMock())
    t = _starting_task(launcher)
    t.self_driven = self_driven
    async with _running_start(t) as start:
        await _reach_or_join(reached, start)
        # Bounds for a start that no longer ends on a stop, as in _stop_while_starting
        await asyncio.wait_for(TaskEngine.stop_task(t, reason='shutdown'), timeout=10)
        with pytest.raises(TaskError) as cut:
            await asyncio.wait_for(start, timeout=5)
    assert (cut.value.code, cut.value.reason) == (TaskError.ENGINE_UNAVAILABLE, 'shutdown')
    fields = cut.value.wire_fields()
    # TASK_ENGINE_UNAVAILABLE carries its reason on the wire
    assert fields.pop('reason') == 'shutdown'
    return fields


class _MadeLate:
    """
    A fake runtime under a fake CLI: what a create asks for is made whatever comes to its CLI (#3503), as the docker
    daemon (measured on Linux) and the API server (measured on k3s) do.

    By default it is made 0.2 s after the create came, and the CLI answers once it is. With ``timeout`` the CLI's own
    timeout cuts the create short, that error raised, and the thing is made before it, after the rollback's first
    removal, or never (``when``). A removal by name forgets it. ``reached`` is set once a create came.
    """

    def __init__(self, cli, created, removed, timeout=None, when='', answer=None):
        """
        Args:
            cli: The fake CLI, whose ``run`` this wraps.
            created: The name a command's args and stdin create, or None.
            removed: The names a command's args remove.
            timeout: The CLI's timeout error, raised for the create; None: the create answers.
            when: With ``timeout``: 'before the timeout', 'after the first removal' or 'never'.
            answer: A removal's answer from the names it removes and those it found made; None: the fake CLI's own.
        """
        self.reached, self._removal = asyncio.Event(), asyncio.Event()
        self._made, self._making = set(), []
        run = cli.run

        async def made_late(args, **kwargs):
            result = await run(args, **kwargs)
            name = created(args, kwargs.get('stdin'))
            if name is not None:
                self.reached.set()
                if timeout is None:
                    self._making.append(asyncio.ensure_future(self._make(name, asyncio.sleep(0.2))))
                    await asyncio.shield(self._making[-1])
                    return result
                if when == 'before the timeout':
                    self._made.add(name)
                elif when == 'after the first removal':
                    self._making.append(asyncio.ensure_future(self._make(name, self._after_removal())))
                raise timeout
            names = removed(args)
            if names:
                found = [n for n in names if n in self._made]
                self._made.difference_update(names)
                self._removal.set()
                if answer is not None:
                    return answer(names, found)
            return result

        cli.run = made_late

    async def _after_removal(self):
        """Until just after the rollback's first removal, which finds nothing yet; made all the same after 5 s with
        no removal, so that left() names it instead of waiting for ever.
        """
        try:
            await asyncio.wait_for(self._removal.wait(), 5)
        except asyncio.TimeoutError:
            return
        await asyncio.sleep(0.05)

    async def _make(self, name, wait):
        """The runtime's own create: a kill of the CLI does not reach it."""
        await wait
        self._made.add(name)

    async def left(self):
        """What is left made, once every create the runtime was making has ended."""
        await asyncio.gather(*self._making)
        return self._made


class _HeldCommand:
    """
    A fake CLI's command that ends only when the test lets it (#3503).

    ``reached`` is set once it runs; ``ended`` gets 'done' when it ended, 'cut short' when a cancel ended it first.
    """

    def __init__(self, cli, matches):
        """
        Args:
            cli: The fake CLI, whose ``run`` this wraps.
            matches: Whether a command's args are the one held.
        """
        self.reached, self.let_end, self.ended = asyncio.Event(), asyncio.Event(), []
        run = cli.run

        async def held(args, **kwargs):
            if matches(args):
                self.reached.set()
                await _until_let(self.let_end, self.ended)
            return await run(args, **kwargs)

        cli.run = held


async def _stop_while_rolling_back(start, removal, failure, match=None):
    """
    Cancel a runtime's start once, as a stop does, while its rollback's ``removal`` runs; then let the removal end.

    The start must wait for the removal, then raise its own failure (#3503).

    Args:
        start: The runtime's start, not awaited yet.
        removal: The ``_HeldCommand`` of the rollback's removal.
        failure: The start's own failure.
        match: What its message says, if checked.
    """
    async with _joined(start, removal.let_end) as start:
        await asyncio.wait_for(removal.reached.wait(), timeout=5)
        # TaskEngine._cancel_launching: the stop's one cancel
        start.cancel()
        for _ in range(5):
            await asyncio.sleep(0)
        assert not start.done() and removal.ended == []
        removal.let_end.set()
        with pytest.raises(failure, match=match):
            await asyncio.wait_for(start, timeout=5)
    assert removal.ended == ['done']


@pytest.mark.asyncio
async def test_a_later_stop_leaves_a_cancelled_start_to_remove_what_it_made(monkeypatch):
    """The first stop gave up while the runtime still removes what its cancelled start made: a later stop waits for
    that again and does not cancel it a second time, which would leave a container or a Job behind.
    """
    monkeypatch.setattr('ai.modules.task.task_engine.CONST_STOP_WAIT_TIMEOUT', 0.05)
    monkeypatch.setattr('ai.modules.task.task_engine.warning', MagicMock())
    reached, removing, removal = asyncio.Event(), asyncio.Event(), []
    t = _starting_task(
        MagicMock(task_data_path='/opt/data', start=_start_that_ends_when_let(reached, removing, removal))
    )
    async with _running_start(t, removing) as start:
        await _reach_or_join(reached, start)
        for reason in ('user', 'ttl'):
            await asyncio.wait_for(TaskEngine.stop_task(t, reason=reason), timeout=5)
        removing.set()
        with pytest.raises(RuntimeError, match='stopped before it started'):
            await asyncio.wait_for(start, timeout=5)
    assert removal == ['done']


def test_an_engine_has_no_values_for_placeholders():
    """Nothing fills a ``${...}`` in a pipeline: an engine loads, keeps and fills no values, so it has nothing for one."""
    task = TaskEngine(
        server=MagicMock(),
        id='t-1',
        project_id='p-1',
        source='s-1',
        engine_key='enginehash:u-1',
        address='acme.p-1.s-1',
        pipeline={},
    )

    for name in ('_env_source', 'started_env', '_load_env', '_default_env', '_resolve_pipeline'):
        assert not hasattr(task, name), name


def test_cap_trace_payload_passes_small_payloads_through():
    """Payloads under the cap pass through IDENTICALLY (same object)."""
    payload = {'op': 'x', 'data': 'y' * 1000}
    assert cap_trace_payload(payload) is payload
    # Falsy payloads are untouched too (no marker for nothing).
    assert cap_trace_payload({}) == {}
    assert cap_trace_payload(None) is None


def test_cap_trace_payload_truncates_oversized_payloads():
    """An over-cap payload becomes the honest marker with a bounded preview."""
    blob = {'data': 'z' * (CONST_TRACE_PAYLOAD_CAP + 100)}
    capped = cap_trace_payload(blob)
    assert capped['truncated'] is True
    assert capped['originalBytes'] > CONST_TRACE_PAYLOAD_CAP
    assert len(capped['preview']) == CONST_TRACE_PREVIEW_BYTES
    # The marker CLIPS to the cap — consumers still get (just under) the
    # full megabyte, and the marker never exceeds the cap itself.
    import json as _json

    assert len(_json.dumps(capped)) <= CONST_TRACE_PAYLOAD_CAP


def test_cap_trace_payload_bound_holds_for_escape_heavy_payloads():
    """The cap must hold for the marker AS SERIALIZED, not the raw slice.

    `preview` holds already-serialized JSON text; re-serializing escapes
    every quote and backslash in it, so an object-heavy payload (unlike the
    plain-'z' fixture above, which needs no escaping) inflates the marker.
    The clamp must size the SERIALIZED marker under the cap.
    """
    import json as _json

    # Thousands of tiny dicts full of quotes and backslashes — every one
    # of the preview's structural characters re-escapes on serialization.
    blob = {'data': [{'k': 'v"\\'}] * (CONST_TRACE_PAYLOAD_CAP // 12)}
    assert len(_json.dumps(blob)) > CONST_TRACE_PAYLOAD_CAP
    capped = cap_trace_payload(blob)
    assert capped['truncated'] is True
    assert len(_json.dumps(capped)) <= CONST_TRACE_PAYLOAD_CAP
    # The trimmed preview still carries real content, not an empty husk.
    assert len(capped['preview']) > CONST_TRACE_PAYLOAD_CAP // 4


def test_cap_trace_payload_leaves_unserializable_payloads_alone():
    """Unserializable payloads pass through — the transport owns that error."""
    payload = {'bad': object()}
    assert cap_trace_payload(payload) is payload


def test_cap_trace_payload_measures_utf8_bytes_not_ascii_escapes():
    """Non-ASCII payloads under the 1 MB UTF-8 cap pass whole; oversized ones report UTF-8 originalBytes."""
    import json as _json

    under_cap = {'data': '日' * 200_000}  # ~600 KB UTF-8 (would be ~1.2 MB ASCII-escaped)
    assert cap_trace_payload(under_cap) is under_cap

    over_cap = {'data': '日' * 400_000}  # ~1.2 MB UTF-8
    expected_bytes = len(_json.dumps(over_cap, ensure_ascii=False).encode('utf-8'))
    capped = cap_trace_payload(over_cap)
    assert capped['truncated'] is True
    assert capped['originalBytes'] == expected_bytes
    assert '日' in capped['preview']
    assert len(_json.dumps(capped, ensure_ascii=False).encode('utf-8')) <= CONST_TRACE_PAYLOAD_CAP


def test_cap_trace_payload_measures_lone_surrogates_as_ascii_escaped():
    """Lone-surrogate traces expand to \\uXXXX escapes when serialized and must not bypass the 1 MB cap."""
    import json as _json

    blob = {'data': '\ud800' * 200_000}
    expected_bytes = len(_json.dumps(blob, ensure_ascii=True).encode('utf-8'))
    assert expected_bytes > CONST_TRACE_PAYLOAD_CAP
    capped = cap_trace_payload(blob)
    assert capped['truncated'] is True
    assert capped['originalBytes'] == expected_bytes
    assert len(_json.dumps(capped, ensure_ascii=True).encode('utf-8')) <= CONST_TRACE_PAYLOAD_CAP


# ---------------------------------------------------------------------------
# on_event: pipeline activity
# ---------------------------------------------------------------------------


def _event_task(trigger='', shared=False):
    """A Task wired far enough to run on_event, with the handlers stubbed (a private engine started by a request)."""
    from unittest.mock import AsyncMock

    t = _task()
    t._run_trigger = trigger
    t.shared = shared
    t._last_pipeline_event = 0.0
    # No node line cut yet, as __init__ leaves it: the output branch masks with this carry
    t._output_cuts = {}
    # The trace branch walks the per-pipe execution stack before anything else.
    t._status.pipeflow = SimpleNamespace(byPipe={})
    t._update_status = MagicMock()
    t._forward_task_event = AsyncMock()
    t._send_status_update = AsyncMock()
    # No stop was requested: an exit the engine reports is the run's own
    t._stop_reason = None
    return t


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'event_type',
    [
        'apaevt_status_counts',
        'apaevt_status_object',
        'apaevt_status_message',
        'apaevt_status_metrics',
        'apaevt_sse',
        'apaevt_trace',
    ],
)
async def test_on_event_engine_event_records_pipeline_activity_on_a_private_engine(event_type):
    """Pipeline work is activity of a private engine off the deploy rail: mid-turn it is not idle."""
    t = _event_task()

    await TaskEngine.on_event(t, {'event': event_type, 'body': {}})

    assert t._last_pipeline_event > 0.0


@pytest.mark.asyncio
async def test_on_event_status_metrics_merges_without_forwarding():
    """Regression R14-C07-03-b1: apaevt_status_metrics updates _task_metrics and
    dev activity without forwarding to _forward_task_event / run logs.
    """
    t = _event_task()
    t._update_status = lambda msg: TaskEngine._update_status(t, msg)
    t._task_metrics = MagicMock()
    t._forward_task_event = AsyncMock()
    payload = {'traces': {'t1': {'ms': 12}}}

    await TaskEngine.on_event(t, {'event': 'apaevt_status_metrics', 'body': {'metrics': payload}})

    t._task_metrics.merge_subprocess_metrics.assert_called_once_with(payload)
    t._forward_task_event.assert_not_called()
    assert t._last_pipeline_event > 0.0


@pytest.mark.asyncio
async def test_readiness_keeps_the_notes_the_nodes_published():
    """Readiness never touches the notes slot. A database node announces its
    Explore button once, possibly before the source reports ready (plan 3.6),
    so the keyed note merged before `service=True` must survive it; the
    source's unkeyed door follows the same rule (readiness is not a writer of
    notes at all). Only a run reset and a source's empty usr message clear.
    """
    t = _event_task()
    t._task_metrics = None
    t._channel_startup_open = True
    t._confirm_running = MagicMock()
    door = {'url-link': '{host}/webhook/{address}', 'address': '{address}'}
    explore = {'open-tool': 'rocketride.sql', 'nodeId': 'postgres_1', 'address': '{address}'}
    t._status.notes = [door, explore]

    await TaskEngine.on_event(t, {'event': 'apaevt_status_state', 'body': {'service': True}})
    assert t._status.notes == [door, explore]
    assert t._status.serviceUp is True and t._confirm_running.called
    await TaskEngine.on_event(t, {'event': 'apaevt_status_state', 'body': {'service': False}})
    assert t._status.notes == [door, explore]
    # The two clearing paths
    assert merge_status_notes([door, explore], []) == []
    TaskEngine._reset_status(t)
    assert t._status.notes == []


@pytest.mark.parametrize('state', list(EngineState))
def test_a_report_of_readiness_never_revives_a_run_that_is_ending(state):
    """One still on its way as a stop begins: the caller of the start would read a start that succeeded (#4532)."""
    t = _event_task()
    t.state, t._status.state = state, TASK_STATE.INITIALIZING.value
    TaskEngine._confirm_running(t)
    if state in (EngineState.STOPPING, EngineState.STOPPED, EngineState.FAILED):
        assert (t.state, t._status.state) == (state, TASK_STATE.INITIALIZING.value)
    else:
        assert (t.state, t._status.state) == (EngineState.RUNNING, TASK_STATE.RUNNING.value)


@pytest.mark.asyncio
async def test_readiness_opens_the_billing_gate_and_a_down_report_takes_one_last_reading_first():
    """Up opens the gate at once; down asks for the last reading, which closes the gate after it (the run's tail is billed)."""
    t = _event_task()
    t._task_metrics = MagicMock()
    t._confirm_running = MagicMock()

    await TaskEngine.on_event(t, {'event': 'apaevt_status_state', 'body': {'service': True}})
    t._task_metrics.set_service_up.assert_called_once_with(True)
    t._task_metrics.close_billing.assert_not_called()

    await TaskEngine.on_event(t, {'event': 'apaevt_status_state', 'body': {'service': False}})
    t._task_metrics.close_billing.assert_called_once_with()
    assert t._task_metrics.set_service_up.call_count == 1, 'the gate is closed by the last reading, not by this report'


@pytest.mark.asyncio
async def test_a_stop_reads_what_the_task_used_before_each_signal(monkeypatch):
    """The container or pod may be gone as soon as a signal is taken: the CPU used so far is billed first."""
    monkeypatch.setattr('ai.modules.task.task_engine.CONST_CANCEL_WAIT_TIMEOUT_SECONDS', 0.05)
    monkeypatch.setattr('ai.modules.task.task_engine.CONST_STOP_WAIT_TIMEOUT', 0.05)
    monkeypatch.setattr('ai.modules.task.task_engine.warning', MagicMock())
    t = _ending_task(None)
    t._termination_lock = asyncio.Lock()
    t._stop_count = 0
    t._gave_up = False
    calls = []
    t._task_metrics = MagicMock(sample_now=AsyncMock(side_effect=lambda: calls.append('sample')))

    async def never_ends():
        """A task that takes neither signal in time."""
        await asyncio.Event().wait()

    t._launch = MagicMock(
        returncode=None,
        terminate=lambda: calls.append('terminate'),
        kill=lambda: calls.append('kill'),
        wait=never_ends,
    )

    await asyncio.wait_for(TaskEngine.stop_task(t, reason='user'), timeout=10)

    assert calls == ['sample', 'terminate', 'sample', 'kill']


@pytest.mark.asyncio
@pytest.mark.parametrize('at', ['terminate', 'kill'])
@pytest.mark.parametrize('gone', [False, True], ids=['running', 'exited-meanwhile'])
async def test_a_stop_that_is_cancelled_during_the_last_reading_still_signals_the_task(monkeypatch, at, gone):
    """The server's shutdown cancels a TTL stop: the wait is cut short, the signal still goes, and the cancel goes on."""
    monkeypatch.setattr('ai.modules.task.task_engine.CONST_METRICS_SIGNAL_WAIT', 3600)
    monkeypatch.setattr('ai.modules.task.task_engine.CONST_CANCEL_WAIT_TIMEOUT_SECONDS', 0.05)
    monkeypatch.setattr('ai.modules.task.task_engine.CONST_STOP_WAIT_TIMEOUT', 0.05)
    monkeypatch.setattr('ai.modules.task.task_engine.warning', MagicMock())
    t = _ending_task(None)
    t._termination_lock = asyncio.Lock()
    t._stop_count = 0
    t._gave_up = False
    calls, reading = [], asyncio.Event()

    async def sample():
        """A reading that does not end, before the signal ``at``."""
        if at == 'terminate' or 'terminate' in calls:
            reading.set()
            await asyncio.Event().wait()

    t._task_metrics = MagicMock(sample_now=sample)

    def signal(name):
        """Note the signal; a process that ended while the reading was made takes none."""

        def send():
            calls.append(name)
            if gone and name == at:
                raise ProcessLookupError

        return send

    async def never_ends():
        """A task that does not take SIGTERM in time."""
        await asyncio.Event().wait()

    t._launch = MagicMock(returncode=None, terminate=signal('terminate'), kill=signal('kill'), wait=never_ends)

    stop = asyncio.ensure_future(TaskEngine.stop_task(t, reason='ttl'))
    await asyncio.wait_for(reading.wait(), timeout=10)
    stop.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(stop, timeout=10)

    assert calls == (['terminate'] if at == 'terminate' else ['terminate', 'kill'])
    t._signal_sample.cancel()


@pytest.mark.asyncio
async def test_a_stop_that_is_cancelled_while_its_boxes_are_read_still_signals_the_task():
    """The read of the boxes of its custom nodes is cut short, the signal still goes, and the cancel goes on."""
    t = _stoppable_task()
    reading = asyncio.Event()

    async def read(engine):
        """A read of the boxes that does not end."""
        reading.set()
        await asyncio.Event().wait()

    t._server.node_boxes = SimpleNamespace(read=read)

    stop = asyncio.ensure_future(TaskEngine.stop_task(t, reason='ttl'))
    await asyncio.wait_for(reading.wait(), timeout=10)
    t._launch.terminate.assert_not_called()
    stop.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(stop, timeout=10)

    t._launch.terminate.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize('reason', ['user', 'ttl'])
async def test_a_stop_that_was_asked_for_waits_for_its_reading(monkeypatch, reason):
    """The usual reading takes a fraction of a second: the signal goes once it is through."""
    monkeypatch.setattr('ai.modules.task.task_engine.CONST_METRICS_SIGNAL_WAIT', 3600)
    t = _ending_task(None)
    t._termination_lock = asyncio.Lock()
    t._stop_count = 0
    t._gave_up = False
    calls = []

    async def sample():
        """A reading that gives the loop back before it is through."""
        for _ in range(50):
            await asyncio.sleep(0)
        calls.append('read')

    t._task_metrics = MagicMock(sample_now=sample)
    t._launch = MagicMock(returncode=None, terminate=lambda: calls.append('terminate'))
    t._launch.wait = AsyncMock(side_effect=lambda: setattr(t._status, 'state', TASK_STATE.CANCELLED.value))

    await asyncio.wait_for(TaskEngine.stop_task(t, reason=reason), timeout=30)

    assert calls == ['read', 'terminate']


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'reason, wait', [('user', 0.01), ('consent revoked', 3600)], ids=['asked-for', 'taken-from-its-callers']
)
async def test_a_slow_reading_does_not_hold_a_stop_signal_back(monkeypatch, reason, wait):
    """A runtime that does not answer: the signal goes after a moment, at once when access was withdrawn; the reading goes on."""
    monkeypatch.setattr('ai.modules.task.task_engine.CONST_METRICS_SIGNAL_WAIT', wait)
    t = _ending_task(None)
    t._termination_lock = asyncio.Lock()
    t._stop_count = 0
    t._gave_up = False
    calls, answered = [], asyncio.Event()

    async def sample():
        """A reading the runtime answers late."""
        calls.append('sample')
        await answered.wait()
        calls.append('read')

    t._task_metrics = MagicMock(sample_now=sample)
    t._launch = MagicMock(returncode=None, terminate=lambda: calls.append('terminate'))
    t._launch.wait = AsyncMock(side_effect=lambda: setattr(t._status, 'state', TASK_STATE.CANCELLED.value))

    await asyncio.wait_for(TaskEngine.stop_task(t, reason=reason), timeout=30)

    assert calls == ['sample', 'terminate']
    answered.set()
    await asyncio.wait_for(t._signal_sample, timeout=30)
    assert calls == ['sample', 'terminate', 'read']


@pytest.mark.asyncio
@pytest.mark.parametrize('at', ['drain', 'reading'])
async def test_a_withdrawn_access_ends_the_wait_of_a_stop_under_way(monkeypatch, at):
    """A user's stop drains or waits for its reading when the consent is revoked: the signal goes at once."""
    monkeypatch.setattr('ai.modules.task.task_engine.CONST_METRICS_SIGNAL_WAIT', 3600)
    monkeypatch.setattr('ai.modules.task.task_engine.CONST_CANCEL_WAIT_TIMEOUT_SECONDS', 3600)
    t = _stoppable_task()
    reading = asyncio.Event()

    async def sample():
        """A reading the runtime never answers."""
        reading.set()
        await asyncio.Event().wait()

    t._task_metrics = MagicMock(sample_now=sample)
    with TaskEngine.request_in_flight(t, 'ctrl-1') if at == 'drain' else contextlib.nullcontext():
        stop = asyncio.create_task(TaskEngine.stop_task(t, reason='user', graceful=True))
        if at == 'reading':
            await asyncio.wait_for(reading.wait(), timeout=10)
        else:
            while t._in_flight_zero is None:
                await asyncio.sleep(0)
        t._launch.terminate.assert_not_called()

        await asyncio.wait_for(TaskEngine.stop_task(t, reason='consent revoked'), timeout=30)
        await asyncio.wait_for(stop, timeout=30)
    t._launch.terminate.assert_called_once()
    t._signal_sample.cancel()


@pytest.mark.asyncio
async def test_a_last_reading_that_fails_never_holds_the_stop_signal_back(monkeypatch):
    """The stop does not depend on billing: a reading that raises is logged, and the signal goes."""
    monkeypatch.setattr('ai.modules.task.task_engine.CONST_CANCEL_WAIT_TIMEOUT_SECONDS', 0.05)
    monkeypatch.setattr('ai.modules.task.task_engine.CONST_STOP_WAIT_TIMEOUT', 0.05)
    monkeypatch.setattr('ai.modules.task.task_engine.warning', MagicMock())
    t = _ending_task(None)
    t._termination_lock = asyncio.Lock()
    t._stop_count = 0
    t._gave_up = False
    t._task_metrics = MagicMock(sample_now=AsyncMock(side_effect=RuntimeError('exec failed')))
    terminated = []
    t._launch = MagicMock(returncode=None, terminate=lambda: terminated.append(True), kill=MagicMock())
    t._launch.wait = AsyncMock(side_effect=lambda: setattr(t._launch, 'returncode', 0) or 0)
    t.debug_message = MagicMock()

    await asyncio.wait_for(TaskEngine.stop_task(t, reason='user'), timeout=10)

    assert terminated == [True]
    assert any('exec failed' in call.args[0] for call in t.debug_message.call_args_list)


@pytest.mark.asyncio
async def test_on_event_stdout_does_not_count_as_activity():
    """Raw node output must not count as idle-timer activity."""
    t = _event_task()

    await TaskEngine.on_event(t, {'event': 'output', 'body': {'output': 'still here'}})

    assert t._last_pipeline_event == 0.0


@pytest.mark.asyncio
async def test_on_event_debugger_passthrough_does_not_count_as_activity():
    """Debugger traffic is not pipeline work and its cadence is not ours to reason about."""
    t = _event_task()

    await TaskEngine.on_event(t, {'event': 'stopped', 'body': {}})

    assert t._last_pipeline_event == 0.0


@pytest.mark.asyncio
@pytest.mark.parametrize('event_type', ['apaevt_status_counts', 'apaevt_sse', 'apaevt_trace'])
@pytest.mark.parametrize(
    'engine',
    [{'trigger': 'schedule'}, {'trigger': 'manual'}, {'shared': True}],
    ids=['schedule', 'run-now', 'shared'],
)
async def test_on_event_is_no_activity_of_a_deploy_rail_or_a_shared_engine(event_type, engine):
    """A deploy-rail run's ttl is its run window, and a shared engine counts its holders' requests only."""
    t = _event_task(**engine)

    await TaskEngine.on_event(t, {'event': event_type, 'body': {}})

    assert t._last_pipeline_event == 0.0


@pytest.mark.asyncio
async def test_on_event_exit_reads_the_key_the_emitters_write():
    """A clean exit must record code 0, not the fallback."""
    t = _event_task()
    t._status.exitCode = None
    t._status.exitMessage = ''
    t._status.state = 0
    t._update_completion_status = MagicMock()
    t._close_run_log = MagicMock()

    await TaskEngine.on_event(t, {'event': 'apaevt_exit', 'body': {'exitCode': 0, 'message': 'COMPLETED'}})

    assert t._status.exitCode == 0
    assert t._status.exitMessage == 'COMPLETED'


@pytest.mark.asyncio
async def test_on_event_exit_still_defaults_when_no_code_is_sent():
    """A malformed exit with no code keeps the pessimistic default."""
    t = _event_task()
    t._status.exitCode = None
    t._status.exitMessage = ''
    t._status.state = 0
    t._update_completion_status = MagicMock()
    t._close_run_log = MagicMock()

    await TaskEngine.on_event(t, {'event': 'apaevt_exit', 'body': {'message': 'Malformed exit message'}})

    assert t._status.exitCode == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('holder', ['this reader', 'none', 'a newer reader'])
async def test_a_reader_delivers_frames_only_while_its_task_holds_it(holder):
    """A frame after the teardown let go of the reader is dropped: no status after the final one, no new chapter.

    A task that ends by itself writes >EXIT*, whose handler runs the whole teardown; the reader then reaches EOF
    and synthesizes >SVC*0. Delivered, that service-down sent a status after the final one and, every run-log
    continuum being closed, opened a new one: a run-begin for a run that was not starting.
    """
    # A reader, and a Task that holds it, whose teardown let go of it, or that a new start gave a newer one
    stdio = TaskEngine.TaskDbgStdio.__new__(TaskEngine.TaskDbgStdio)
    parent = SimpleNamespace(stamp_log_event=MagicMock(), on_event=AsyncMock())
    parent._debug_stdio = {'this reader': stdio, 'none': None, 'a newer reader': object()}[holder]
    stdio._parent_task = parent

    # The service-down the reader synthesizes when the task's stdout ends
    await TaskEngine.TaskDbgStdio.on_event(stdio, {'event': 'apaevt_status_state', 'body': {'service': False}})

    # Stamped and handled only while the Task holds this reader
    delivered = 1 if holder == 'this reader' else 0
    assert parent.stamp_log_event.call_count == delivered
    assert parent.on_event.await_count == delivered


# ---------------------------------------------------------------------------
# on_event / apaevt_trace — the trace level that means "no traces"
# ---------------------------------------------------------------------------


def _trace_task(level):
    """A task ready to take one apaevt_trace, with the fan-out captured."""
    from unittest.mock import AsyncMock

    from rocketride import TASK_STATUS

    t = _task(status=TASK_STATUS())
    t._last_event_time = 0.0
    t._status_updated = False
    t._pipelineTraceLevel = level
    t.build_event = MagicMock(
        side_effect=lambda name, body=None, event_time=None: {
            'event': name,
            'body': dict(body or {}, eventTime=event_time),
        }
    )
    t._accumulate_analytics = MagicMock()

    async def forward(event_type, message=None, numbered=None):
        """The forwarder's contract the trace relies on: the caller's step runs on the numbered body."""
        if numbered is not None and isinstance((message or {}).get('body'), dict):
            numbered(message['body'])

    t._forward_task_event = AsyncMock(side_effect=forward)
    return t


_TRACE_MESSAGE = {
    'event': 'apaevt_trace',
    'body': {
        'op': 'enter',
        'pipeId': 0,
        'componentId': 'parse',
        'traceId': 7,
        'trace': {'text': 'hello'},
        'eventTime': 1_000.0,
    },
}


@pytest.mark.asyncio
@pytest.mark.parametrize('level', ['metadata', 'summary', 'full'])
async def test_a_real_trace_level_still_derives_a_flow_event(level):
    """The levels that ask for tracing keep every part of the fan-out."""
    t = _trace_task(level)

    await TaskEngine.on_event(t, dict(_TRACE_MESSAGE))

    t._forward_task_event.assert_awaited_once()
    t._accumulate_analytics.assert_called_once()
    assert t.build_event.call_args.kwargs['body']['trace'] == {'text': 'hello'}


@pytest.mark.asyncio
async def test_an_sse_event_leaves_with_the_wire_trace_id():
    """The engine's bare counter becomes `{nodeId}.{engineId}.{traceId}` where the event leaves the task process (plan 7.4)."""
    t = _trace_task('full')
    t.engine_id = 4
    t._forward_task_event = TaskEngine._forward_task_event.__get__(t)  # the real forwarder stamps the body
    t._server.broadcast_task_event = AsyncMock()
    t._holds = {'dev.user-1.acme.proj-test.src-id': True}
    t._run_logs = {}
    t._run_log_streams = {}
    t._run_logs_left = {}
    t._run_logs_borrowed = {}
    t._run_logs_left_borrowed = {}
    t._run_log_open_lock = asyncio.Lock()
    t._run_logs_ending = False
    t._run_log_failed = set()
    message = {'event': 'apaevt_sse', 'body': {'pipeId': 0, 'traceId': 7, 'type': 'thinking', 'data': {}}}

    await TaskEngine.on_event(t, message)

    sent = t._server.broadcast_task_event.await_args.kwargs['event']
    assert sent['body']['traceId'] == '1.4.7'
    assert sent['body']['engineKey'] == 'enginehash:user-1'


@pytest.mark.asyncio
@pytest.mark.parametrize('level', ['none', '', None])
async def test_a_trace_derives_a_flow_whatever_the_engine_default_level(level):
    """
    The engine emits >DBG per BINDING at the binding's own trace level (plan
    7.4): a trace that arrives here was asked for by its binding, so the
    engine's default level (`none` for a shared engine, absent on an old task
    file) no longer gates the flow derivation. A holder tracing FULL on an
    engine whose default is `none` sees its flow.
    """
    t = _trace_task(level)
    await TaskEngine.on_event(t, dict(_TRACE_MESSAGE))
    t._forward_task_event.assert_awaited_once()
    t._accumulate_analytics.assert_called_once()
    assert t.build_event.call_args.kwargs['body']['trace'] == {'text': 'hello'}
    assert t._status_updated is True
    assert t._status.pipeflow.byPipe == {0: ['parse']}


@pytest.mark.asyncio
async def test_a_trace_never_sets_the_engine_wide_pipe_count():
    """
    The engine does not report its pipe count: a holder of a shared engine
    must not learn it (a holder count in disguise). pipeflow.totalPipes stays
    on the contract at its default 0, even if a body still carried the field.
    """
    t = _trace_task('full')

    await TaskEngine.on_event(t, {**_TRACE_MESSAGE, 'body': {**_TRACE_MESSAGE['body'], 'totalPipes': 5}})

    assert t._status.pipeflow.totalPipes == 0


# ---------------------------------------------------------------------------
# saas_pipeline_violation — what a hosted engine refuses to launch
# ---------------------------------------------------------------------------

_SERVICES = {
    'rocketride.mcp_client': {'capabilities': ['invoke'], 'path': 'nodes.tool_mcp_client'},
    'rocketride.filesys': {'capabilities': ['filesystem', 'noremote', 'security', 'nosaas'], 'path': 'nodes.filesys'},
    'rocketride.llm_openai': {'capabilities': ['invoke'], 'path': 'nodes.llm_openai'},
}


def _get_service(provider):
    """Stand-in for rocketlib.getServiceDefinition, which is case-insensitive."""
    return _SERVICES.get(provider.lower())


def _violation(*components):
    return saas_pipeline_violation({'schema': 2, 'components': list(components)}, _get_service)


def test_saas_gate_allows_ordinary_nodes_and_the_mcp_client():
    """The MCP client's transport is its connection's: the gate has nothing of it to read, the node refuses stdio."""
    assert _violation({'id': 'a', 'provider': 'rocketride.llm_openai'}) is None
    assert _violation({'id': 'm', 'provider': 'rocketride.mcp_client', 'config': {}}) is None


def test_saas_gate_refuses_nosaas_nodes():
    assert 'not available on RocketRide Cloud' in _violation({'id': 'f', 'provider': 'rocketride.filesys'})
    # Provider lookup is case-insensitive
    assert 'not available on RocketRide Cloud' in _violation({'id': 'f', 'provider': 'RocketRide.FileSys'})


def test_saas_gate_sees_a_nosaas_node_that_the_request_resolved_from_the_rail(monkeypatch):
    """A node the rail serves is not in the engine's registry; the hosted gate
    still reads its capabilities, as the request resolved it, and refuses it.
    """
    import rocketlib

    import ai.modules.task.task_engine as engine

    monkeypatch.setattr(engine, '_is_saas_engine', lambda: True)
    monkeypatch.setattr(rocketlib, 'getServiceDefinition', lambda provider: None)
    pipeline = {'schema': 2, 'components': [{'id': 'src', 'provider': 'rocketride.text_output'}]}

    # Unknown to both: refused, the gate fails closed (whether the node is nosaas cannot be read)
    with engine.node_store.using({}):
        refusal = engine.hosted_refusal(pipeline)
    assert refusal and 'not known to this server' in refusal

    resolved = {'rocketride.text_output': {'definition': {'capabilities': ['nosaas']}, 'entry': {}, 'schema': {}}}
    with engine.node_store.using(resolved):
        refusal = engine.hosted_refusal(pipeline)
    assert refusal and 'not available on RocketRide Cloud' in refusal


@pytest.mark.parametrize('provider', ['rocketride.no_such_node', ''])
def test_saas_gate_refuses_a_node_with_no_definition(provider):
    """
    Fails closed: a provider with no service definition (or none named) cannot be shown not to be nosaas, so it is
    refused (failing first: it passed, safe only because component_facts refused unknown providers first).
    """
    problem = saas_pipeline_violation(
        {
            'schema': 2,
            'components': [
                {'id': 'a', 'provider': 'rocketride.llm_openai'},
                {'id': 'x', 'name': 'Mystery', 'provider': provider},
            ],
        },
        _get_service,
    )
    assert problem == (
        f'Node "Mystery" ({provider}) is not known to this server, so it cannot be shown to be available on '
        'RocketRide Cloud.'
    )


def test_is_saas_engine_treats_a_failure_to_tell_as_hosted(monkeypatch):
    """
    Fails closed: when the account's capabilities cannot be read, the engine is taken as hosted, so the hosted
    policy holds (failing first: any exception answered False, an OSS engine with no gate).
    """
    import ai.account
    import ai.modules.task.task_engine as engine

    class Unreadable:
        @property
        def capabilities(self):
            raise RuntimeError('the account provider failed')

    monkeypatch.setattr(engine, 'startup_args', lambda: [])
    monkeypatch.setattr(ai.account, 'account', Unreadable(), raising=False)
    assert engine._is_saas_engine() is True

    # The pair: capabilities that read and name no saas are not hosted
    monkeypatch.setattr(ai.account, 'account', SimpleNamespace(capabilities=()), raising=False)
    assert engine._is_saas_engine() is False


# ---------------------------------------------------------------------------
# engine_env_violation — what every engine refuses for its own environment (R427)
# ---------------------------------------------------------------------------

#: The repository root, for reading the nodes' own constants without importing them
_REPO_ROOT = Path(__file__).resolve().parents[6]

_ENV_SERVICES = {
    'rocketride.graph_hydradb': {'capabilities': ['invoke'], 'path': 'nodes.graph_hydradb'},
    'rocketride.reducto': {'capabilities': [], 'path': 'nodes.reducto'},
    'rocketride.twelvelabs': {'capabilities': [], 'path': 'nodes.twelvelabs'},
    'rocketride.llamaparse': {'capabilities': [], 'path': 'nodes.llamaparse'},
    'rocketride.db_firestore': {'capabilities': ['invoke'], 'path': 'nodes.db_firestore'},
    # another provider on the HydraDB node: matching is on the module
    'rocketride.hydra_alias': {'capabilities': [], 'path': 'nodes.graph_hydradb'},
    'rocketride.llm_openai': {'capabilities': ['invoke'], 'path': 'nodes.llm_openai'},
}

_HYDRADB_ELSEWHERE = 'https://hydradb.example.internal/'


def _env_service(provider):
    """Stand-in for rocketlib.getServiceDefinition, which is case-insensitive."""
    return _ENV_SERVICES.get(provider.lower())


def _env_violation(environ, *components):
    return engine_env_violation({'schema': 2, 'components': list(components)}, _env_service, environ)


def _sentence(variable):
    return next(sentence for _, name, sentence in CONST_ENGINE_ENV_REFUSALS if name == variable)


@pytest.mark.parametrize(
    ('provider', 'variable'),
    [
        ('rocketride.reducto', 'REDUCTO_BASE_URL'),
        ('rocketride.twelvelabs', 'TWELVELABS_BASE_URL'),
        ('rocketride.llamaparse', 'LLAMA_CLOUD_BASE_URL'),
    ],
)
def test_env_refusal_refuses_a_node_while_its_variable_is_set(provider, variable):
    """Set, the variable refuses the component, naming it and the variable, never the value."""
    component = {'id': 'n1', 'name': 'Parse invoices', 'provider': provider}
    refusal = _env_violation({variable: 'https://secret-endpoint.example'}, component)

    assert refusal == f'Node "Parse invoices" ({provider}): {_sentence(variable)}'
    assert 'secret-endpoint' not in refusal


@pytest.mark.parametrize(
    ('provider', 'variable'),
    [
        ('rocketride.reducto', 'REDUCTO_BASE_URL'),
        ('rocketride.twelvelabs', 'TWELVELABS_BASE_URL'),
        ('rocketride.llamaparse', 'LLAMA_CLOUD_BASE_URL'),
    ],
)
@pytest.mark.parametrize('value', [None, '', '   '])
def test_env_refusal_passes_a_node_whose_variable_is_unset_or_blank(provider, variable, value):
    environ = {} if value is None else {variable: value}
    assert _env_violation(environ, {'id': 'n1', 'provider': provider}) is None


def test_env_refusal_reads_each_nodes_own_variable_only():
    """Another node's variable refuses nothing; a pipe without these nodes is never refused."""
    environ = {
        'REDUCTO_BASE_URL': 'x',
        'TWELVELABS_BASE_URL': 'x',
        'LLAMA_CLOUD_BASE_URL': 'x',
        'HYDRA_DB_BASE_URL': _HYDRADB_ELSEWHERE,
    }
    assert (
        _env_violation(
            environ, {'id': 'a', 'provider': 'rocketride.llm_openai'}, {'id': 'b', 'provider': 'rocketride.unknown'}
        )
        is None
    )
    assert _env_violation({'REDUCTO_BASE_URL': 'x'}, {'id': 't', 'provider': 'rocketride.twelvelabs'}) is None


def test_engine_env_warnings_warns_for_firestore_emulator_host_without_value():
    """FIRESTORE_EMULATOR_HOST warns on db_firestore without leaking the host value, and stays silent otherwise."""
    pipe = {'schema': 2, 'components': [{'id': 'fs_1', 'name': 'Orders DB', 'provider': 'rocketride.db_firestore'}]}
    warns = engine_env_warnings(pipe, _env_service, {'FIRESTORE_EMULATOR_HOST': '127.0.0.1:59996'})
    expected = next(sentence for _, var, sentence in CONST_ENGINE_ENV_WARNINGS if var == 'FIRESTORE_EMULATOR_HOST')
    assert warns == [{'id': 'fs_1', 'message': f'Node "Orders DB" (rocketride.db_firestore): {expected}'}]
    assert '59996' not in warns[0]['message']
    assert engine_env_warnings(pipe, _env_service, {}) == []
    assert engine_env_warnings(pipe, _env_service, {'FIRESTORE_EMULATOR_HOST': '   '}) == []
    other = {'schema': 2, 'components': [{'id': 'l1', 'provider': 'rocketride.llm_openai'}]}
    assert engine_env_warnings(other, _env_service, {'FIRESTORE_EMULATOR_HOST': '127.0.0.1:59996'}) == []
    assert (
        engine_env_warnings(
            {'schema': 2, 'components': 123}, _env_service, {'FIRESTORE_EMULATOR_HOST': '127.0.0.1:59996'}
        )
        == []
    )


@pytest.mark.parametrize(
    'config',
    [
        {},
        # The database is the connection's: the node keeps its collection
        {'collection': 'memories'},
        # An old config's endpoint is no escape: the connection's Custom endpoint is the node's now
        {'base_url': 'https://hydradb.mine.example'},
        {'profile': 'old-shape'},
    ],
)
def test_env_refusal_refuses_hydradb_while_the_engine_names_another_endpoint(config):
    """The connection's endpoint cannot be seen here, so any HydraDB component is refused, naming no value."""
    refusal = _env_violation(
        {'HYDRA_DB_BASE_URL': _HYDRADB_ELSEWHERE}, {'id': 'h', 'provider': 'rocketride.graph_hydradb', 'config': config}
    )
    assert refusal == f'Node "h" (rocketride.graph_hydradb): {_sentence("HYDRA_DB_BASE_URL")}'
    assert 'internal' not in refusal


@pytest.mark.parametrize(
    'value',
    [
        '',
        '   ',
        CONST_HYDRADB_DEFAULT_BASE_URL,
        CONST_HYDRADB_DEFAULT_BASE_URL + '/',
        ' ' + CONST_HYDRADB_DEFAULT_BASE_URL,
    ],
)
def test_env_refusal_passes_hydradb_when_the_variable_names_the_default_or_nothing(value):
    component = {'id': 'h', 'provider': 'rocketride.graph_hydradb', 'config': {}}
    assert _env_violation({'HYDRA_DB_BASE_URL': value}, component) is None


def test_env_refusal_matches_the_hydradb_node_not_the_provider_name():
    refusal = _env_violation(
        {'HYDRA_DB_BASE_URL': _HYDRADB_ELSEWHERE}, {'id': 'h', 'provider': 'RocketRide.Hydra_Alias'}
    )
    assert refusal and 'HYDRA_DB_BASE_URL is set on this engine' in refusal


def test_the_hydradb_default_is_the_nodes_own():
    """The engine does not import the node: this pins its copy to the node's DEFAULT_BASE_URL."""
    node = _REPO_ROOT / 'nodes' / 'src' / 'nodes' / 'graph_hydradb'
    tree = ast.parse((node / 'hydradb_client.py').read_text(encoding='utf-8'))
    defaults = [
        statement.value.value
        for statement in tree.body
        if isinstance(statement, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == 'DEFAULT_BASE_URL' for target in statement.targets)
    ]
    assert defaults == [CONST_HYDRADB_DEFAULT_BASE_URL]


@pytest.mark.parametrize('saas', [False, True])
def test_hosted_refusal_runs_the_env_table_on_every_engine(monkeypatch, saas):
    """The table is not the hosted policy: a self-hosted engine refuses too, before the hosted gate is asked."""
    import rocketlib

    import ai.modules.task.task_engine as engine

    monkeypatch.setattr(engine, '_is_saas_engine', lambda: saas)
    monkeypatch.setattr(rocketlib, 'getServiceDefinition', _env_service)
    asked = []
    monkeypatch.setattr(engine, 'saas_pipeline_violation', lambda *a, **k: asked.append(True))
    pipeline = {'schema': 2, 'components': [{'id': 'h', 'provider': 'rocketride.graph_hydradb', 'config': {}}]}

    refusal = engine.hosted_refusal(pipeline, environ={'HYDRA_DB_BASE_URL': _HYDRADB_ELSEWHERE})
    assert refusal == f'Node "h" (rocketride.graph_hydradb): {_sentence("HYDRA_DB_BASE_URL")}'
    assert asked == []

    # Unset: nothing refused here, and a hosted engine goes on to its own policy
    assert engine.hosted_refusal(pipeline, environ={}) is None
    assert asked == ([True] if saas else [])


def test_hosted_refusal_reads_the_engine_process_environment_by_default(monkeypatch):
    import rocketlib

    import ai.modules.task.task_engine as engine

    monkeypatch.setattr(engine, '_is_saas_engine', lambda: False)
    monkeypatch.setattr(rocketlib, 'getServiceDefinition', _env_service)
    pipeline = {'schema': 2, 'components': [{'id': 'r', 'provider': 'rocketride.reducto'}]}

    monkeypatch.delenv('REDUCTO_BASE_URL', raising=False)
    assert engine.hosted_refusal(pipeline) is None
    monkeypatch.setenv('REDUCTO_BASE_URL', 'https://eu.platform.reducto.ai')
    assert engine.hosted_refusal(pipeline) == f'Node "r" (rocketride.reducto): {_sentence("REDUCTO_BASE_URL")}'


@pytest.mark.asyncio
async def test_a_self_hosted_engine_start_refuses_a_node_whose_variable_is_set(monkeypatch):
    """The engine's own start on a non-hosted engine refuses before anything is spawned, and ends the run."""
    import rocketlib

    import ai.modules.task.task_engine as engine

    monkeypatch.setattr(rocketlib, 'getServiceDefinition', _env_service)
    monkeypatch.setenv('TWELVELABS_BASE_URL', 'https://elsewhere.example')
    t = _flag_task(engine, monkeypatch)
    t._pipeline = {'schema': 2, 'components': [{'id': 'src', 'provider': 'rocketride.twelvelabs'}]}
    spawn = AsyncMock()
    monkeypatch.setattr(engine.asyncio, 'create_subprocess_exec', spawn)

    with pytest.raises(ValueError, match='TWELVELABS_BASE_URL is set'):
        await TaskEngine.start_task(t)

    spawn.assert_not_called()
    t._terminated.assert_awaited_once()


# ---------------------------------------------------------------------------
# Exit code when the task sends no >EXIT event
# ---------------------------------------------------------------------------


def _exit_task(exit_event_seen=False):
    from rocketride import TASK_STATUS

    t = _task(status=TASK_STATUS())  # a first run: exitCode starts at 0
    t._exit_event_seen = exit_event_seen
    t._stop_reason = None
    t._crash = None
    t._process_killed = False
    t._start_failed = False
    t._launch = None
    t.nodes = {}
    t.platform_nodes = {}
    return t


@pytest.mark.asyncio
async def test_process_exit_code_used_when_no_exit_event():
    """A task that exits before it can report (a refusal) is not recorded as exit 0."""
    t = _exit_task()
    await TaskEngine._apply_process_exit_code(t, 1, t._stop_reason)
    assert t._status.exitCode == 1
    assert t._status.exitMessage == 'Stopped'


@pytest.mark.asyncio
async def test_refusal_warning_becomes_exit_message_when_no_exit_event():
    """A task self-refusal warning (e.g. conflicting node pins) becomes exitMessage without the file:line wrapper."""
    t = _exit_task()
    t._status.errors = ['Error*Failed to compile constraints: unsatisfiable*/srv/depends.py:1,371']
    t._status.warnings = [
        'Warning*Refusing to run: node_a and node_b cannot be installed together: six==1.* vs six==2.*/srv/node.py:512'
    ]
    await TaskEngine._apply_process_exit_code(t, 1, t._stop_reason)
    assert t._status.exitCode == 1
    assert t._status.exitMessage == (
        'Refusing to run: node_a and node_b cannot be installed together: six==1.* vs six==2.'
    )


@pytest.mark.asyncio
async def test_refusal_exit_message_names_the_node_by_its_id():
    """The exit message names a node by its id (rocketride.qa), not its folder, as the server log does."""
    t = _exit_task()
    t.nodes, t.platform_nodes = {'rocketride.qa': {}}, {'rocketride.other': {}}
    t._status.warnings = [
        'Warning*Refusing to run: rocketride__qa cannot be installed with the engine: × No solution*node.py:2'
    ]
    await TaskEngine._apply_process_exit_code(t, 1, t._stop_reason)
    assert t._status.exitMessage == 'Refusing to run: rocketride.qa cannot be installed with the engine: × No solution'


@pytest.mark.asyncio
async def test_refusal_warning_after_running_does_not_become_exit_message():
    """A warning starting with Refusing to run emitted by a running task is not reused as exitMessage on later failure."""
    t = _exit_task()
    t._status.warnings = ['Warning*Refusing to run: transient node check*/srv/node.py:512']
    await TaskEngine._apply_process_exit_code(t, 1, t._stop_reason, was_running=True)
    assert t._status.exitCode == 1
    assert t._status.exitMessage == 'Stopped'


@pytest.mark.asyncio
async def test_fatal_console_output_becomes_exit_message_and_error_outcome():
    """R08-C05-03-b1: a startup fatal exit without >EXIT surfaces the Fatal: line even before a backtrace."""
    t = _ending_task(1, was_running=False)
    # As the task's console output reaches the engine: the line is kept from there, and nothing else of it
    t._output_cuts = {}
    for output in ('Fatal: Failed to open log file /nonexistent/dir/x.log 2\n', '  #0 0x1234 backtrace frame\n'):
        await TaskEngine.on_event(t, {'event': 'output', 'body': {'output': output}})
    logged = []
    t.debug_task_message = lambda msg, **kw: logged.append(msg)
    run_log = AsyncMock()
    t._run_logs = {'dev.user-1.acme.proj-test.src-id': run_log}

    await TaskEngine._terminated(t)

    expected = 'Fatal: Failed to open log file /nonexistent/dir/x.log 2'
    assert t._status.exitCode == 1
    assert t._status.exitMessage == expected
    assert any(f'terminated abnormally with exit code 1: {expected}' in m for m in logged)
    assert run_log.end_run.await_args.args[:2] == ('error', expected)


@pytest.mark.asyncio
async def test_exit_event_wins_over_process_exit_code():
    t = _exit_task(exit_event_seen=True)
    t._status.exitMessage = 'Completed'
    await TaskEngine._apply_process_exit_code(t, 1, t._stop_reason)
    assert (t._status.exitCode, t._status.exitMessage) == (0, 'Completed')


@pytest.mark.asyncio
async def test_requested_stop_keeps_its_exit_code():
    """The kill signal of a user stop is not a task failure (no dashboard task_error)."""
    t = _exit_task()
    t._stop_reason = 'user'
    await TaskEngine._apply_process_exit_code(t, -9, t._stop_reason)
    assert t._status.exitCode == 0


@pytest.mark.asyncio
async def test_unknown_process_exit_code_is_not_success():
    """The process did not exit in time: that is not a completed task."""
    t = _exit_task()
    await TaskEngine._apply_process_exit_code(t, None, t._stop_reason)
    assert t._status.exitCode == 1


@pytest.mark.asyncio
async def test_exit_event_marks_the_run_as_reported():
    t = _exit_task()
    await TaskEngine.on_event(t, {'type': 'event', 'event': 'apaevt_exit', 'body': {'exitCode': 3, 'message': 'boom'}})
    assert t._exit_event_seen is True
    assert (t._status.exitCode, t._status.exitMessage) == (3, 'boom')


def test_a_new_run_starts_from_exit_code_zero():
    """A run started again after an error: a stop by the server, which keeps the code, must not read the old one."""
    t = _analytics_task()
    t.info = {}
    t._status.exitCode = 3
    t._status.exitMessage = 'boom'
    TaskEngine._reset_status(t)
    assert (t._status.exitCode, t._status.exitMessage) == (0, '')


class _ExitingProcess:
    """A subprocess whose output has closed but which is not reaped until wait()."""

    def __init__(self, code):
        self.returncode = None
        self._code = code

    async def wait(self):
        self.returncode = self._code
        return self._code


@pytest.mark.asyncio
async def test_exit_code_is_read_after_the_process_is_reaped():
    """The exit code is the one wait() reaps, not the None the closed output leaves."""
    t = _exit_task()
    t._launch = _ExitingProcess(1)
    assert await TaskEngine._process_exit_code(t) == 1


@pytest.mark.asyncio
async def test_no_process_counts_as_failed():
    """A task with no launch exits with 1."""
    t = _exit_task()
    t._launch = None
    assert await TaskEngine._process_exit_code(t) == 1


class _LingeringProcess:
    """Output closed, but the process only exits once it is killed."""

    lost = None
    ended_before_kill = False

    def __init__(self):
        self.returncode = None
        self.killed = False

    async def wait(self):
        if not self.killed:
            await asyncio.sleep(3600)
        self.returncode = -9
        return -9

    def kill(self):
        self.killed = True


@pytest.mark.asyncio
async def test_a_process_that_does_not_exit_is_killed_and_reaped(monkeypatch):
    """A process that outlives the wait is killed, then its exit code is reaped."""
    import ai.modules.task.task_engine as te

    monkeypatch.setattr(te, 'CONST_CANCEL_WAIT_TIMEOUT_SECONDS', 0.05)
    t = _exit_task()
    t._launch = _LingeringProcess()
    assert await TaskEngine._process_exit_code(t) == -9
    assert t._launch.killed

    # The server's own kill is not a crash
    await TaskEngine._apply_process_exit_code(t, -9, t._stop_reason)
    assert t._crash is None


# ---------------------------------------------------------------------------
# A crash the engine reported with >EXIT*Crash
# ---------------------------------------------------------------------------

_SEGV = {'exitCode': 1, 'message': 'Application received system signal: SIGSEGV', 'crash': True}


def _ending_task(process_exit_code, *, was_running=True):
    """An engine whose output has closed, for running the real _terminated()."""
    t = _exit_task()
    t._terminated_called = False
    t._teardown_done = asyncio.Event()
    t._is_terminating = False
    t.state = EngineState.RUNNING if was_running else EngineState.STARTING
    t._debug_stdio = t._data_client = t._task_metrics = t._launch = None
    t._launcher = SimpleNamespace(isolated=False)
    t._status_update_task = None
    t._final_events_sent = True
    t._stop_reason = None
    t._run_trigger = None
    t._bindings = {}
    t.files = None
    t._server.engine_crashed = MagicMock()
    t._send_status_update = AsyncMock()
    t._forward_task_event = AsyncMock()
    t._process_exit_code = AsyncMock(return_value=process_exit_code)
    return t


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'stop_reason, status, exit_code, exit_message, outcome',
    [
        (None, 'Stopped unexpectedly', 1, 'Stopped unexpectedly', 'error'),
        # A crash during a requested stop is part of the stop
        ('user', 'Stopped', 0, '', 'cancelled'),
    ],
)
async def test_a_reported_crash_ends_the_task(stop_reason, status, exit_code, exit_message, outcome):
    t = _ending_task(-6)
    t._stop_reason = stop_reason
    run_log = AsyncMock()
    # Two holding controls on one continuum: it completes once
    t._run_logs = {'dev.user-1.acme.proj-test.src-id': run_log, 'dev.user-2.acme.proj-test.src-id': run_log}
    await TaskEngine.on_event(t, {'type': 'event', 'event': 'apaevt_exit', 'body': dict(_SEGV)})
    await TaskEngine._terminated(t)
    assert (t._status.status, t._status.exitCode, t._status.exitMessage) == (status, exit_code, exit_message)
    run_log.end_run.assert_awaited_once()
    assert run_log.end_run.await_args.args[0] == outcome


@pytest.mark.asyncio
async def test_a_crash_after_running_leaves_the_holders_dormant():
    """A reported crash takes the same path as any abnormal exit: the engine is dormant and its holders restart it (plan 7.2)."""
    t = _ending_task(-6)
    await TaskEngine.on_event(t, {'type': 'event', 'event': 'apaevt_exit', 'body': dict(_SEGV)})
    await TaskEngine._terminated(t)
    assert t._status.status == 'Stopped unexpectedly'
    assert t._status.state == TASK_STATE.CANCELLED.value
    assert t.state is EngineState.STOPPED
    assert t.dormant_reason == 'crash'
    t._server.engine_crashed.assert_called_once_with(t)


_RESOLVER = 'Error*Failed to compile constraints: × No solution found when resolving dependencies*depends.py:1'
_REFUSAL = 'Warning*Refusing to run: rocketride__qa cannot be installed with the engine: × No solution*node.py:2'


@pytest.mark.parametrize(
    'errors, warnings, said',
    [
        # A refused start: the resolver's error comes first, the refusal naming the node after it
        ([_RESOLVER], [_REFUSAL], _REFUSAL),
        ([_RESOLVER, 'Error*later*x:1'], ['Warning*other*x:1', _REFUSAL, 'Warning*after*x:1'], _REFUSAL),
        # Two refusals: the last one is what the run last said
        (
            [],
            [_REFUSAL, 'Warning*Refusing to run: node b could not be fetched (gone)*node.py:3'],
            'Warning*Refusing to run: node b could not be fetched (gone)*node.py:3',
        ),
        # No refusal: the last error, else the last warning, as before
        (['Error*first*x:1', 'Error*last*x:1'], ['Warning*w*x:1'], 'Error*last*x:1'),
        ([], ['Warning*one*x:1', 'Warning*two*x:1'], 'Warning*two*x:1'),
        ([], [], None),
        (None, None, None),
    ],
)
def test_the_abnormal_end_reason_prefers_the_runs_refusal(errors, warnings, said):
    assert abnormal_end_reason(errors, warnings) == said


@pytest.mark.asyncio
async def test_an_abnormal_end_is_logged_at_the_default_level_naming_the_refusal(monkeypatch):
    """A refused start is a warning on the server log, whose reason is the refusal naming the node."""
    import ai.modules.task.task_engine as engine

    warned = []
    monkeypatch.setattr(engine, 'warning', warned.append)
    t = _ending_task(1, was_running=False)
    t.debug_task_message = MagicMock()
    t._status.errors = [_RESOLVER]
    t._status.warnings = [_REFUSAL]
    await TaskEngine._terminated(t)
    assert t._status.status == 'Stopped'
    assert warned == [f'Task {t.id} terminated abnormally with exit code 1: {_REFUSAL}']
    t.debug_task_message.assert_any_call(f'terminated abnormally with exit code 1: {_REFUSAL}')


@pytest.mark.parametrize(
    'text, providers, named',
    [
        # The run's node, by the folder it unpacks it into, is named by its id
        (_REFUSAL, ['rocketride.qa'], _REFUSAL.replace('rocketride__qa', 'rocketride.qa')),
        # Only whole names: a longer folder of another node keeps its own id, a node the run lacks is untouched
        (
            'a rocketride__qa_x and rocketride__qa then acme__b',
            ['rocketride.qa', 'rocketride.qa_x'],
            'a rocketride.qa_x and rocketride.qa then acme__b',
        ),
        ('xrocketride__qa', ['rocketride.qa'], 'xrocketride__qa'),
        # An id with no dot is its own folder; no node, no change
        ('llm_x cannot be installed', ['llm_x'], 'llm_x cannot be installed'),
        (_REFUSAL, [], _REFUSAL),
    ],
)
def test_a_runs_node_folder_is_logged_as_the_nodes_id(text, providers, named):
    assert named_by_node(text, providers) == named


@pytest.mark.asyncio
async def test_the_abnormal_end_warning_names_the_node_by_its_id(monkeypatch):
    import ai.modules.task.task_engine as engine

    warned = []
    monkeypatch.setattr(engine, 'warning', warned.append)
    t = _ending_task(1, was_running=False)
    t.nodes, t.platform_nodes = {'rocketride.qa': {}}, {'rocketride.other': {}}
    t._status.warnings = [_REFUSAL]
    await TaskEngine._terminated(t)
    assert warned == [
        f'Task {t.id} terminated abnormally with exit code 1: '
        'Warning*Refusing to run: rocketride.qa cannot be installed with the engine: × No solution*node.py:2'
    ]


@pytest.mark.asyncio
async def test_an_abnormal_end_that_said_nothing_is_logged_with_its_exit_code(monkeypatch):
    import ai.modules.task.task_engine as engine

    warned = []
    monkeypatch.setattr(engine, 'warning', warned.append)
    t = _ending_task(3, was_running=False)
    await TaskEngine._terminated(t)
    assert warned == [f'Task {t.id} terminated abnormally with exit code 3']


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['completed', 'stopped', 'crashed'])
async def test_other_ends_add_no_abnormal_end_warning(monkeypatch, kind):
    import ai.modules.task.task_engine as engine

    warned = []
    monkeypatch.setattr(engine, 'warning', warned.append)
    t = _ending_task(0 if kind == 'completed' else 1)
    t._status.warnings = [_REFUSAL]
    if kind == 'stopped':
        t._stop_reason = 'user'
    if kind == 'crashed':
        await TaskEngine.on_event(t, {'type': 'event', 'event': 'apaevt_exit', 'body': dict(_SEGV)})
    await TaskEngine._terminated(t)
    assert not [w for w in warned if 'terminated abnormally' in w]


@pytest.mark.asyncio
async def test_the_abnormal_end_warning_is_masked(monkeypatch):
    import ai.modules.task.task_engine as engine

    warned = []
    monkeypatch.setattr(engine, 'warning', warned.append)
    t = _ending_task(1, was_running=False)
    t._status.warnings = ['Warning*Refusing to run: key sk-secret-value leaked*node.py:2']
    t.masked_log_line = lambda text: text.replace('sk-secret-value', '***')
    await TaskEngine._terminated(t)
    assert warned == [
        f'Task {t.id} terminated abnormally with exit code 1: Warning*Refusing to run: key *** leaked*node.py:2'
    ]


@pytest.mark.asyncio
@pytest.mark.full
async def test_a_spawn_stop_ends_by_its_term_and_waits_for_the_teardown(monkeypatch):
    """A signal to a local child arrives: the stop needs no kill, waits for a slow teardown, and gives up on nothing."""
    said = []
    monkeypatch.setattr('ai.modules.task.task_engine.warning', said.append)
    # The child is an engine, and how long one takes to end on its signal is the host's affair: on a hosted
    # macOS runner busy with other suites it took more than the 5 s the stop allows before it kills. The case
    # is that the signal is enough, so the child is given a minute to show it
    monkeypatch.setattr('ai.modules.task.task_engine.CONST_CANCEL_WAIT_TIMEOUT_SECONDS', 60)
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        '-c',
        'import time; time.sleep(60)',
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        t = _ending_task(None)
        del t._process_exit_code
        t._termination_lock = asyncio.Lock()
        t._stop_count = 0
        t._launch = SubprocessLaunch(process, 0, None, SimpleNamespace(release_port=MagicMock()))
        t._launch.kill = MagicMock(wraps=t._launch.kill)

        async def output_closes():
            """The stdio reader's EOF starts the teardown, a slow one here."""
            await process.stdout.read()
            await asyncio.sleep(0.3)
            await TaskEngine._terminated(t)

        eof = asyncio.ensure_future(output_closes())
        await asyncio.wait_for(TaskEngine.stop_task(t, reason='user'), timeout=90)

        assert eof.done() and process.returncode is not None
        assert (t.state, t._status.status) == (EngineState.STOPPED, 'Stopped')
        t._launch.kill.assert_not_called()
        assert said == []
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()


@pytest.mark.asyncio
async def test_a_stop_that_lets_go_while_the_launch_starts_leaves_the_engine_running(monkeypatch):
    """The runtime's cancelled start outlasts the stop's bound while it removes what it made: no launch to signal yet.

    The engine is left running, so the server keeps its key, until a launch the start still brings, which the start's
    guard kills, has ended.
    """
    monkeypatch.setattr('ai.modules.task.task_engine.CONST_STOP_WAIT_TIMEOUT', 0.05)
    monkeypatch.setattr('ai.modules.task.task_engine.warning', MagicMock())
    t = _ending_task(None, was_running=False)
    t._termination_lock = asyncio.Lock()
    t._stop_count = 0
    t._gave_up = False

    await asyncio.wait_for(TaskEngine.stop_task(t, reason='user'), timeout=10)

    assert t.state is EngineState.STOPPING and t._launch is None
    assert t.left_running
    t._launch = MagicMock(returncode=None)
    assert t.left_running
    t._launch.returncode = -9
    assert not t.left_running


@pytest.mark.asyncio
@pytest.mark.full
async def test_a_spawn_stop_that_lets_go_after_its_child_ended_holds_no_key(monkeypatch):
    """The child ends on its TERM, but its teardown never starts (no output reader here): the stop lets go.

    Only a launch that still runs is left running; this one has its exit code.
    """
    monkeypatch.setattr('ai.modules.task.task_engine.CONST_STOP_WAIT_TIMEOUT', 0.05)
    monkeypatch.setattr('ai.modules.task.task_engine.warning', MagicMock())
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        '-c',
        'import time; time.sleep(60)',
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    t = _ending_task(None)
    t._termination_lock = asyncio.Lock()
    t._stop_count = 0
    t._gave_up = False
    t._launch = SubprocessLaunch(process, 0, None, SimpleNamespace(release_port=MagicMock()))

    try:
        await asyncio.wait_for(TaskEngine.stop_task(t, reason='user'), timeout=10)

        assert process.returncode is not None and t.state is EngineState.STOPPING
        assert not t.left_running
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()


def _stoppable_task():
    """Minimal running TaskEngine stub with a mock launch that exits on terminate()."""
    t = _ending_task(None)
    t._termination_lock = asyncio.Lock()
    t._stop_count = 0
    t._gave_up = False
    t._in_flight = 0
    t._in_flight_zero = None
    t._drain_aborted = False
    exited = asyncio.Event()

    def _terminate():
        t._launch.returncode = 0
        t._status.state = TASK_STATE.COMPLETED.value
        exited.set()

    t._launch = SimpleNamespace(
        returncode=None,
        terminate=MagicMock(side_effect=_terminate),
        kill=MagicMock(side_effect=_terminate),
        wait=exited.wait,
    )
    return t


@pytest.mark.asyncio
async def test_stop_task_drains_in_flight_request_before_terminate(monkeypatch):
    """Graceful stop waits for in-flight requests to finish before sending SIGTERM and rejects new sends."""
    monkeypatch.setattr('ai.modules.task.task_engine.CONST_CANCEL_WAIT_TIMEOUT_SECONDS', 2.0)
    t = _stoppable_task()
    release = asyncio.Event()
    entered = asyncio.Event()

    async def in_flight():
        with TaskEngine.request_in_flight(t, 'ctrl-1'):
            entered.set()
            await release.wait()

    req = asyncio.create_task(in_flight())
    await entered.wait()

    stop = asyncio.create_task(TaskEngine.stop_task(t, reason='user', graceful=True))
    await asyncio.sleep(0.02)
    assert t.state is EngineState.STOPPING
    assert not t._is_terminating
    t._launch.terminate.assert_not_called()

    with pytest.raises(RuntimeError, match='terminating'):
        await TaskEngine._send_data(t, {'command': 'rrext_data', 'arguments': {}})

    release.set()
    await req
    await asyncio.wait_for(stop, timeout=2.0)
    t._launch.terminate.assert_called_once()


@pytest.mark.asyncio
async def test_stop_task_drain_respects_timeout_and_non_graceful_interrupts(monkeypatch):
    """After drain expiry stop_task still sends SIGTERM with a full grace window before kill, and defaults off."""
    monkeypatch.setattr('ai.modules.task.task_engine.CONST_CANCEL_WAIT_TIMEOUT_SECONDS', 0.05)
    t = _stoppable_task()
    with TaskEngine.request_in_flight(t, 'ctrl-1'):
        await asyncio.wait_for(TaskEngine.stop_task(t, reason='user', graceful=True), timeout=2.0)
    t._launch.terminate.assert_called_once()
    t._launch.kill.assert_not_called()

    # If the engine ignores SIGTERM after drain expiry, stop_task waits the full grace window before kill().
    grace = 0.08
    monkeypatch.setattr('ai.modules.task.task_engine.CONST_CANCEL_WAIT_TIMEOUT_SECONDS', grace)
    t_stuck = _stoppable_task()
    exited = asyncio.Event()
    events: list[tuple[str, float]] = []
    loop = asyncio.get_running_loop()

    def _ignore_term():
        events.append(('terminate', loop.time()))

    def _force_kill():
        events.append(('kill', loop.time()))
        t_stuck._launch.returncode = -9
        t_stuck._status.state = TASK_STATE.COMPLETED.value
        exited.set()

    t_stuck._launch = SimpleNamespace(
        returncode=None,
        terminate=MagicMock(side_effect=_ignore_term),
        kill=MagicMock(side_effect=_force_kill),
        wait=exited.wait,
    )
    with TaskEngine.request_in_flight(t_stuck, 'ctrl-1'):
        await asyncio.wait_for(TaskEngine.stop_task(t_stuck, reason='user', graceful=True), timeout=2.0)
    assert [name for name, _ in events] == ['terminate', 'kill']
    assert events[1][1] - events[0][1] >= grace * 0.8

    monkeypatch.setattr('ai.modules.task.task_engine.CONST_CANCEL_WAIT_TIMEOUT_SECONDS', 10.0)
    t2 = _stoppable_task()
    with TaskEngine.request_in_flight(t2, 'ctrl-1'):
        # Default graceful=False skips drain even when reason='user' (e.g. caller-supplied stop_engine reason)
        await asyncio.wait_for(TaskEngine.stop_task(t2, reason='user'), timeout=2.0)
    t2._launch.terminate.assert_called_once()

    t3 = _stoppable_task()
    with TaskEngine.request_in_flight(t3, 'ctrl-1'):
        graceful = asyncio.create_task(TaskEngine.stop_task(t3, reason='user', graceful=True))
        await asyncio.sleep(0.02)
        t3._launch.terminate.assert_not_called()
        revoked = asyncio.create_task(TaskEngine.stop_task(t3, reason='connection revoked'))
        await asyncio.wait_for(asyncio.gather(graceful, revoked), timeout=2.0)
    t3._launch.terminate.assert_called_once()


@pytest.mark.asyncio
async def test_stop_task_cancel_and_teardown_abort_drain(monkeypatch):
    """Cancelling during drain terminates the subprocess; _teardown wakes a waiting drain immediately."""
    monkeypatch.setattr('ai.modules.task.task_engine.CONST_CANCEL_WAIT_TIMEOUT_SECONDS', 10.0)
    t = _stoppable_task()
    with TaskEngine.request_in_flight(t, 'ctrl-1'):
        stop = asyncio.create_task(TaskEngine.stop_task(t, reason='user', graceful=True))
        await asyncio.sleep(0.02)
        stop.cancel()
        with pytest.raises(asyncio.CancelledError):
            await stop
    assert t._is_terminating is True
    t._launch.terminate.assert_called_once()

    t2 = _stoppable_task()
    with TaskEngine.request_in_flight(t2, 'ctrl-1'):
        stop2 = asyncio.create_task(TaskEngine.stop_task(t2, reason='user', graceful=True))
        await asyncio.sleep(0.02)
        t2._launch.returncode = 0
        await TaskEngine._teardown(t2)
        await asyncio.wait_for(stop2, timeout=2.0)
    assert t2._drain_aborted is True

    # S5: stop_engine with caller-supplied reason='user' still stops non-gracefully
    from ai.modules.task.task_server import TaskServer

    t3 = SimpleNamespace(holds=frozenset())
    ts = SimpleNamespace(
        _engines=SimpleNamespace(get=lambda _k: t3, unregister=lambda _e: None),
        _task_control={},
        _engine_unavailable={},
        _engines_stopping=set(),
        _drop_engine=lambda _e: None,
        debug_message=lambda _m: None,
        _stop_engine_now=AsyncMock(),
    )
    await TaskServer.stop_engine(ts, 'k', 'user')
    ts._stop_engine_now.assert_awaited_once_with(t3, 'user')


@pytest.mark.asyncio
async def test_stop_task_allows_admitted_continuation_during_graceful_drain():
    """During STOPPING before _is_terminating, admitted pipe continuations pass while new bindings fail."""
    from ai.modules.task.types import TaskError

    t = _stoppable_task()
    t.state = EngineState.STOPPING
    t._is_terminating = False
    t._drain_aborted = False
    t._channel_signalled = False
    t._data_lock = asyncio.Lock()
    t._data_token = 'tok'
    t._bindings = {'cid-1': SimpleNamespace(control_key='ctrl-1')}
    t.trace_ref = lambda _n: 'prefix/0'
    t._data_client = SimpleNamespace(
        dap_request=AsyncMock(return_value={'success': True, 'body': {'ok': True}}),
        did_fail=lambda _r: False,
        build_event=lambda name, body: {'event': name, 'body': body},
        _send=AsyncMock(),
    )

    for rejected in (
        {'command': 'rrext_process', 'arguments': {'subcommand': 'open', '_caller': {'correlationId': 'cid-1'}}},
        {'command': 'rrext_process', 'arguments': {'subcommand': 'process', '_caller': {'correlationId': 'cid-1'}}},
        {
            'command': 'rrext_process',
            'arguments': {'subcommand': 'write', 'pipeId': 1, '_caller': {'correlationId': 'unknown'}},
        },
    ):
        with pytest.raises(RuntimeError, match='terminating'):
            await TaskEngine._send_data(t, rejected)

    cont = {
        'command': 'rrext_process',
        'arguments': {'subcommand': 'write', 'pipeId': 1, '_caller': {'correlationId': 'cid-1'}},
    }
    resp = await TaskEngine._send_data(t, cont)
    assert resp == {'success': True, 'body': {'ok': True}}

    # Once the teardown starts, the engine's end cuts a frame of a pipe open on it: the request may have run in part
    t._is_terminating = True
    with pytest.raises(TaskError) as cut:
        await TaskEngine._send_data(t, cont)
    assert (cut.value.code, cut.value.wire_fields()) == (TaskError.STOPPED, {'mayHaveRun': True})


@pytest.mark.asyncio
async def test_stop_task_rechecks_in_flight_after_drain_wake(monkeypatch):
    """If a continuation enters request_in_flight after zero.set() before stop_task resumes, stop_task keeps waiting."""
    monkeypatch.setattr('ai.modules.task.task_engine.CONST_CANCEL_WAIT_TIMEOUT_SECONDS', 5.0)
    t = _stoppable_task()
    release_first = asyncio.Event()
    release_second = asyncio.Event()
    second_started = asyncio.Event()

    async def first_and_continuation():
        with TaskEngine.request_in_flight(t, 'ctrl-1'):
            await release_first.wait()
        # Same event-loop turn as zero.set(): continuation enters before stop_task resumes.
        with TaskEngine.request_in_flight(t, 'ctrl-1'):
            second_started.set()
            await release_second.wait()

    work = asyncio.create_task(first_and_continuation())
    await asyncio.sleep(0)

    stop = asyncio.create_task(TaskEngine.stop_task(t, reason='user', graceful=True))
    await asyncio.sleep(0.02)
    t._launch.terminate.assert_not_called()

    release_first.set()
    await second_started.wait()
    await asyncio.sleep(0.02)
    assert t._in_flight == 1
    t._launch.terminate.assert_not_called()

    release_second.set()
    await asyncio.gather(work, asyncio.wait_for(stop, timeout=2.0))
    t._launch.terminate.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize('cancelled_again', [False, True])
async def test_a_stop_cancelled_while_it_drains_reads_what_the_task_used_then_signals(monkeypatch, cancelled_again):
    """The drain's own signal is no exception: the reading comes first, and a second cancel cuts the wait, never the signal."""
    monkeypatch.setattr('ai.modules.task.task_engine.CONST_METRICS_SIGNAL_WAIT', 3600)
    monkeypatch.setattr('ai.modules.task.task_engine.CONST_CANCEL_WAIT_TIMEOUT_SECONDS', 10.0)
    t = _stoppable_task()
    calls = []
    reading, read = asyncio.Event(), asyncio.Event()

    async def sample():
        """A reading that lasts until ``read`` is set."""
        calls.append('sample')
        reading.set()
        await read.wait()

    t._task_metrics = MagicMock(sample_now=sample)
    signal = t._launch.terminate.side_effect
    t._launch.terminate.side_effect = lambda: (calls.append('terminate'), signal())
    with TaskEngine.request_in_flight(t, 'ctrl-1'):
        stop = asyncio.create_task(TaskEngine.stop_task(t, reason='user', graceful=True))
        while t._in_flight_zero is None:
            await asyncio.sleep(0)
        stop.cancel()
        await asyncio.wait_for(reading.wait(), timeout=10)
        assert calls == ['sample']
        if cancelled_again:
            stop.cancel()
        else:
            read.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(stop, timeout=10)
    assert calls == ['sample', 'terminate']
    read.set()
    await asyncio.wait_for(t._signal_sample, timeout=10)


@pytest.mark.asyncio
async def test_release_hold_drains_before_releasing_last_hold_when_graceful():
    """Graceful release of the last hold stops and drains the engine before engine.release() closes bindings."""
    from ai.modules.task.task_server import TaskServer

    order = []
    engine = SimpleNamespace(holds={'ctrl-1'}, is_live=True)

    def _release(key):
        order.append(('release', key))
        engine.holds.discard(key)
        return len(engine.holds)

    engine.release = _release

    async def _stop(eng, reason, *, graceful=False):
        order.append(('stop', graceful))
        assert ('ctrl-1' in eng.holds) is graceful

    ts = SimpleNamespace(_stop_engine_now=_stop)
    control = SimpleNamespace(key='ctrl-1', draining=[])
    await TaskServer.release_hold(ts, engine, control, 'user', graceful=True)
    assert order == [('stop', True), ('release', 'ctrl-1')]

    order.clear()
    engine.holds = {'ctrl-1'}
    await TaskServer.release_hold(ts, engine, control, 'ops', graceful=False)
    assert order[0] == ('release', 'ctrl-1')
    assert order[1][0] == 'stop'


@pytest.mark.asyncio
async def test_a_crash_before_running_is_a_failed_start():
    """An engine that crashed before it confirmed running failed its start and is not retried."""
    t = _ending_task(-6, was_running=False)
    await TaskEngine.on_event(t, {'type': 'event', 'event': 'apaevt_exit', 'body': dict(_SEGV)})
    await TaskEngine._terminated(t)
    assert t._status.status == 'Stopped unexpectedly'
    assert t.state is EngineState.FAILED
    assert t.dormant_reason is None
    t._server.engine_crashed.assert_not_called()


@pytest.mark.asyncio
async def test_a_start_that_failed_never_completes_whatever_its_exit_code():
    """The start failed after launching a child that exited 0 by itself: the run failed, it never completed."""
    # The start's handler marked the failure; the child had already exited with 0
    t = _ending_task(0, was_running=False)
    t._start_failed = True
    run_log = AsyncMock()
    t._run_logs = {'dev.user-1.acme.proj-test.src-id': run_log}

    await TaskEngine._terminated(t)

    # A failed start, as one with another exit code ends: not retried, its run log closed as an error
    assert (t._status.status, t._status.state) == ('Failed to start', TASK_STATE.CANCELLED.value)
    assert t.state is EngineState.FAILED and t.dormant_reason is None
    assert run_log.end_run.await_args.args[0] == 'error'
    t._server.engine_crashed.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'exit_code, stop_reason, expected_outcome',
    [
        (137, None, 'error'),
        (143, 'ttl', 'ok'),
        (143, 'user', 'cancelled'),
    ],
)
async def test_post_ready_unrequested_nonzero_exit_records_error_while_preserving_ttl_and_user_stop(
    exit_code, stop_reason, expected_outcome
):
    """#4987307889: an unrequested nonzero exit after readiness records outcome='error', not 'cancelled'."""
    t = _ending_task(exit_code, was_running=True)
    t._stop_reason = stop_reason
    run_log = AsyncMock()
    t._run_logs = {'dev.user-1.acme.proj-test.src-id': run_log}

    await TaskEngine._terminated(t)

    assert run_log.end_run.await_args.args[0] == expected_outcome


# ---------------------------------------------------------------------------
# A shared engine's exit text: its holders read a fixed sentence, the ops stream the real one
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_each_holder_of_a_shared_engine_reads_the_fixed_end_and_the_ops_stream_the_real_one():
    """What a shared engine did last may be another holder's work: no holder's run log carries its exit text."""
    t = _ending_task(-6)
    t.shared = True
    t._server.broadcast_server_event = AsyncMock()
    first, second = AsyncMock(), AsyncMock()
    # Two holders, each on its own continuum
    t._run_logs = {'dev.user-1.acme.proj-test.src-id': first, 'dev.user-2.acme.proj-test.src-id': second}

    await TaskEngine.on_event(t, {'type': 'event', 'event': 'apaevt_exit', 'body': dict(_SEGV)})
    await TaskEngine._terminated(t)

    assert t._status.exitMessage == 'Stopped unexpectedly'
    for run_log in (first, second):
        run_log.end_run.assert_awaited_once()
        assert run_log.end_run.await_args.args[1] == SHARED_EXIT_CRASHED
    ends = [
        call.args[1]['body']
        for call in t._server.broadcast_server_event.await_args_list
        if call.args[1]['body'].get('kind') == 'apaevt_engine_end'
    ]
    assert len(ends) == 1
    assert ends[0]['exitMessage'] == 'Stopped unexpectedly' and ends[0]['outcome'] == 'error'
    assert ends[0]['engineKey'] == t.engine_key


@pytest.mark.asyncio
async def test_the_one_holder_of_a_private_engine_reads_its_own_engines_exit_text():
    """A private engine's end is its owner's own: the run log carries the real text, and nothing goes to the ops stream."""
    t = _ending_task(-6)
    t._server.broadcast_server_event = AsyncMock()
    run_log = AsyncMock()
    t._run_logs = {'dev.user-1.acme.proj-test.src-id': run_log}

    await TaskEngine.on_event(t, {'type': 'event', 'event': 'apaevt_exit', 'body': dict(_SEGV)})
    await TaskEngine._terminated(t)

    assert run_log.end_run.await_args.args[1] == 'Stopped unexpectedly'
    assert not [
        call
        for call in t._server.broadcast_server_event.await_args_list
        if call.args[1]['body'].get('kind') == 'apaevt_engine_end'
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'exit_event, stop_reason, was_running, expected, real',
    [
        # A node that could not load: the engine reported why and exited before it confirmed running
        (
            {'exitCode': 1, 'message': "Node 'llm_1' could not load: No module named 'mistralai'"},
            None,
            False,
            SHARED_EXIT_START_FAILED,
            "Node 'llm_1' could not load: No module named 'mistralai'",
        ),
        # A crash while it ran
        (dict(_SEGV), None, True, SHARED_EXIT_CRASHED, 'Stopped unexpectedly'),
        # A requested stop
        (None, 'user', True, SHARED_EXIT_STOPPED, ''),
        # Any other end: a non-zero exit after it ran, no crash
        ({'exitCode': 1, 'message': 'the queue closed'}, None, True, SHARED_EXIT_STOPPED, 'the queue closed'),
    ],
)
async def test_the_one_holder_of_a_shared_engine_reads_how_it_ended_and_the_ops_stream_why(
    exit_event, stop_reason, was_running, expected, real
):
    """
    A sole holder of a shared engine may not own its pipe: it reads how the engine ended, never the engine's text.

    The run log's end and a waiting request's error read the same sentence; the ops stream carries the real text.
    """
    from ai.modules.task.types import TaskError

    t = _ending_task(0 if exit_event is None else 1, was_running=was_running)
    t.shared = True
    t._stop_reason = stop_reason
    t._server.broadcast_server_event = AsyncMock()
    run_log = AsyncMock()
    t._run_logs = {'dev.user-1.acme.proj-test.src-id': run_log}

    if exit_event is not None:
        await TaskEngine.on_event(t, {'type': 'event', 'event': 'apaevt_exit', 'body': exit_event})
    await TaskEngine._terminated(t)

    # The run log's end
    assert run_log.end_run.await_args.args[1] == expected
    # A request that was waiting on the engine
    with pytest.raises(TaskError) as stopped:
        await TaskEngine.wait_for_running(t)
    assert (stopped.value.code, str(stopped.value)) == (TaskError.STOPPED, expected)
    # The ops stream: the real text, once
    ends = [
        call.args[1]['body']
        for call in t._server.broadcast_server_event.await_args_list
        if call.args[1]['body'].get('kind') == 'apaevt_engine_end'
    ]
    assert [end['exitMessage'] for end in ends] == [real]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'exit_event, stop_reason, was_running, kind, sentence',
    [
        # A node that could not load: a failed start, with the engine's own text
        (
            {'exitCode': 1, 'message': "Node 'llm_1' could not load: No module named 'mistralai'"},
            None,
            False,
            'failed_to_start',
            SHARED_EXIT_START_FAILED,
        ),
        # A crash while it ran
        (dict(_SEGV), None, True, 'stopped_unexpectedly', SHARED_EXIT_CRASHED),
        # A non-zero exit after it ran, no crash
        ({'exitCode': 1, 'message': 'the queue closed'}, None, True, 'exited_with_error', SHARED_EXIT_STOPPED),
        # A requested stop is no failure: nothing is recorded
        (None, 'user', True, None, None),
    ],
)
async def test_a_shared_engines_failure_is_recorded_for_the_team_that_publishes_it(
    exit_event, stop_reason, was_running, kind, sentence, monkeypatch
):
    """
    A shared engine that fails writes the publishing team's record: the kind, its sentence, the engine's text, the
    controls that held it and the one that started it (deployment_failures decides what of the text is kept).
    """
    from ai.modules.task import deployment_failures

    recorded = AsyncMock(return_value=1)
    monkeypatch.setattr(deployment_failures, 'record_engine_end', recorded)
    starter = SimpleNamespace(name='starter')
    other = SimpleNamespace(name='other')
    t = _ending_task(0 if exit_event is None else 1, was_running=was_running)
    t.shared = True
    t._stop_reason = stop_reason
    t._server.broadcast_server_event = AsyncMock()
    t._server.control_by_key = {'starter-key': starter, 'other-key': other}.__getitem__
    t._holds = {'starter-key': False, 'other-key': False}
    t._first_holder = 'starter-key'
    t._run_logs = {}
    t._run_log_streams = {}
    t._run_logs_left = {}
    t._run_logs_borrowed = {}
    t._run_logs_left_borrowed = {}

    if exit_event is not None:
        await TaskEngine.on_event(t, {'type': 'event', 'event': 'apaevt_exit', 'body': exit_event})
    await TaskEngine._terminated(t)

    if kind is None:
        recorded.assert_not_awaited()
        return
    recorded.assert_awaited_once()
    _account, controls, got_kind, got_sentence, text, got_starter = recorded.await_args.args
    assert (got_kind, got_sentence) == (kind, sentence)
    assert controls == [starter, other] and got_starter is starter
    assert text == t._status.exitMessage
    if kind == 'stopped_unexpectedly':
        assert recorded.await_args.kwargs.get('signal') == t._crash
    else:
        assert 'signal' not in recorded.await_args.kwargs


@pytest.mark.asyncio
@pytest.mark.parametrize('first_holder', ['', 'gone-key'], ids=['no-first-holder', 'first-holder-gone'])
async def test_a_shared_engines_failure_without_its_starter_is_recorded_with_no_starter(first_holder, monkeypatch):
    """
    An engine that failed before any control took a hold (its first holder is the empty one __init__ leaves), or
    whose first holder's control is gone by its end, still writes the record, with no starter: deployment_failures
    then leaves the engine's text out.
    """
    from ai.modules.task import deployment_failures

    recorded = AsyncMock(return_value=1)
    monkeypatch.setattr(deployment_failures, 'record_engine_end', recorded)
    other = SimpleNamespace(name='other')
    t = _ending_task(1)
    t.shared = True
    t._server.broadcast_server_event = AsyncMock()
    t._server.control_by_key = {'other-key': other}.__getitem__
    t._holds = {'other-key': False}
    t._first_holder = first_holder
    t._run_logs = {}
    t._run_log_streams = {}
    t._run_logs_left = {}
    t._run_logs_borrowed = {}
    t._run_logs_left_borrowed = {}

    await TaskEngine.on_event(t, {'type': 'event', 'event': 'apaevt_exit', 'body': dict(_SEGV)})
    await TaskEngine._terminated(t)

    recorded.assert_awaited_once()
    _account, controls, got_kind, _sentence, _text, got_starter = recorded.await_args.args
    assert controls == [other] and got_kind == 'stopped_unexpectedly' and got_starter is None


@pytest.mark.asyncio
async def test_a_stop_asked_for_after_a_crash_does_not_turn_the_holders_sentence_into_a_stop(monkeypatch):
    # Failing first: holder_exit_text read the live stop reason, so a stop asked for after the teardown had already
    # classified the end as a crash made a waiting request (and any later reader) read "The shared engine stopped"
    from ai.modules.task import deployment_failures

    monkeypatch.setattr(deployment_failures, 'record_engine_end', AsyncMock(return_value=1))
    t = _ending_task(1)
    t.shared = True
    t._server.broadcast_server_event = AsyncMock()
    t._server.control_by_key = {}.__getitem__
    t._holds = {}
    t._first_holder = ''
    t._run_logs = {}
    t._run_log_streams = {}
    t._run_logs_left = {}
    t._run_logs_borrowed = {}
    t._run_logs_left_borrowed = {}

    await TaskEngine.on_event(t, {'type': 'event', 'event': 'apaevt_exit', 'body': dict(_SEGV)})
    await TaskEngine._terminated(t)
    t._stop_reason = 'user'

    assert TaskEngine.holder_exit_text(t) == SHARED_EXIT_CRASHED


@pytest.mark.asyncio
async def test_a_private_engines_end_records_nothing(monkeypatch):
    """A private engine's holder reads its own text in its run log: no failure record is written for it."""
    from ai.modules.task import deployment_failures

    recorded = AsyncMock(return_value=1)
    monkeypatch.setattr(deployment_failures, 'record_engine_end', recorded)
    t = _ending_task(1)
    t._server.broadcast_server_event = AsyncMock()
    t._run_logs = {}
    t._run_log_streams = {}
    t._run_logs_left = {}
    t._run_logs_borrowed = {}
    t._run_logs_left_borrowed = {}

    await TaskEngine.on_event(t, {'type': 'event', 'event': 'apaevt_exit', 'body': dict(_SEGV)})
    await TaskEngine._terminated(t)

    recorded.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_failure_record_the_history_never_answers_is_given_up_and_the_teardown_ends(monkeypatch):
    """
    Failing first: the teardown awaited the failure record with no bound, so a deployment history whose append
    never returned held the teardown (and a failed start, which waits for it under its key's start lock) for as
    long as the store took. The record is now given up after CONST_FAILURE_RECORD_TIMEOUT with one warning that
    names the project, and the teardown carries on to its end.
    """
    import ai.modules.task.task_engine as engine
    from ai.modules.task import deployment_failures

    async def never_answers(*args, **kwargs):
        await asyncio.Event().wait()

    monkeypatch.setattr(deployment_failures, 'record_engine_end', never_answers)
    # raising=False: on an engine without the bound the case still runs, and fails on the hang it pins
    monkeypatch.setattr(engine, 'CONST_FAILURE_RECORD_TIMEOUT', 0.05, raising=False)
    warned = []
    monkeypatch.setattr(engine, 'warning', warned.append)
    t = _ending_task(1)
    t.shared = True
    # A shared engine has no project of its own (its project id is ''): the warning names the engine
    t.project_id = ''
    t._stop_reason = None
    t._server.broadcast_server_event = AsyncMock()
    t._server.control_by_key = {'starter-key': SimpleNamespace(name='starter')}.__getitem__
    t._holds = {'starter-key': False}
    t._first_holder = 'starter-key'
    t._run_logs = {}
    t._run_log_streams = {}
    t._run_logs_left = {}
    t._run_logs_borrowed = {}
    t._run_logs_left_borrowed = {}

    await TaskEngine.on_event(t, {'type': 'event', 'event': 'apaevt_exit', 'body': dict(_SEGV)})
    await asyncio.wait_for(TaskEngine._terminated(t), 5)

    assert len(warned) == 1
    assert t.engine_key in warned[0] and 'was not recorded' in warned[0]


@pytest.mark.asyncio
async def test_a_request_waiting_on_a_stopped_private_engine_reads_its_engines_exit_text():
    """A private engine's end is its owner's own: a waiting request's STOPPED error carries the engine's text."""
    from ai.modules.task.types import TaskError

    t = _task(
        status=SimpleNamespace(name='', state=TASK_STATE.CANCELLED.value, exitMessage='the private run failed here')
    )

    with pytest.raises(TaskError) as stopped:
        await TaskEngine.wait_for_running(t)

    assert (stopped.value.code, str(stopped.value)) == (TaskError.STOPPED, 'the private run failed here')


@pytest.mark.asyncio
async def test_a_run_that_exits_0_after_its_start_completes():
    """The same exit with no failed start is a run that completed: its run log closes ok."""
    t = _ending_task(0)
    run_log = AsyncMock()
    t._run_logs = {'dev.user-1.acme.proj-test.src-id': run_log}

    await TaskEngine._terminated(t)

    assert (t._status.status, t._status.state) == ('Completed', TASK_STATE.COMPLETED.value)
    assert t.state is EngineState.STOPPED
    assert run_log.end_run.await_args.args[0] == 'ok'


@pytest.mark.asyncio
async def test_a_start_cancelled_while_a_completed_run_tears_down_leaves_it_completed():
    """The run read as completed keeps that reading: the run log closes ok even if the start marks itself failed
    while the teardown still sends its final events.
    """
    # A run that exited 0; its start is cancelled (marking it failed) while the final status goes out
    t = _ending_task(0)
    run_log = AsyncMock()
    t._run_logs = {'dev.user-1.acme.proj-test.src-id': run_log}

    async def cancelled_meanwhile(*args, **kwargs):
        """The final status on its way, with the start's cancellation marking it failed during the await."""
        t._start_failed = True

    t._forward_task_event = AsyncMock(side_effect=cancelled_meanwhile)

    await TaskEngine._terminated(t)

    # One classification for both: completed, and the run log says ok
    assert (t._status.status, t._status.state) == ('Completed', TASK_STATE.COMPLETED.value)
    assert run_log.end_run.await_args.args[0] == 'ok'


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('start_failed', 'status', 'outcome'),
    [(True, 'Failed to start', 'error'), (False, 'Completed', 'ok')],
    ids=['failed-start', 'completed'],
)
async def test_a_stop_recorded_while_the_run_tears_down_changes_nothing_of_its_end(start_failed, status, outcome):
    """R219: the stop's reason is read once with the final state: one recorded during the final events (an idle expiry
    here) gives neither the end event a reason nor the run log another outcome or reason.
    """
    # A run that exited 0, its start failed or not; a stop is recorded while the final status goes out
    t = _ending_task(0, was_running=not start_failed)
    t._start_failed = start_failed
    t._final_events_sent = False
    run_log = AsyncMock()
    t._run_logs = {'dev.user-1.acme.proj-test.src-id': run_log}

    async def stopped_meanwhile(*args, **kwargs):
        """The final events on their way, with a stop recorded during the first of them."""
        t._stop_reason = 'ttl'

    t._forward_task_event = AsyncMock(side_effect=stopped_meanwhile)

    await TaskEngine._terminated(t)

    # One reading for all: the final status, the end event with no reason, and the run log's outcome and reason
    assert t._status.status == status
    ends = [
        call.args[1]['body']
        for call in t._forward_task_event.await_args_list
        if call.args[1].get('event') == 'apaevt_task' and call.args[1]['body'].get('action') == 'end'
    ]
    assert len(ends) == 1 and 'reason' not in ends[0]
    assert run_log.end_run.await_args.args[0] == outcome
    assert run_log.end_run.await_args.kwargs['reason'] is None


@pytest.mark.asyncio
async def test_a_stop_recorded_after_a_crash_leaves_it_a_crash():
    """R219: the run ended by a crash; an idle expiry recorded while it tears down does not make it a clean stop."""
    # A running engine whose process died of a segfault; a stop arrives while the teardown reads its exit code
    t = _ending_task(-11)
    exit_code = t._process_exit_code

    async def stopped_meanwhile():
        """The exit code, with an idle expiry recorded while it was read."""
        t._stop_reason = 'ttl'
        return await exit_code()

    t._process_exit_code = stopped_meanwhile
    run_log = AsyncMock()
    t._run_logs = {'dev.user-1.acme.proj-test.src-id': run_log}

    await TaskEngine._terminated(t)

    # A crash: the holders dormant, the server told, the run log closed as an error with no stop reason
    assert t._status.status == 'Stopped unexpectedly' and t.dormant_reason == 'crash'
    t._server.engine_crashed.assert_called_once_with(t)
    assert run_log.end_run.await_args.args[0] == 'error'
    assert run_log.end_run.await_args.kwargs['reason'] is None


@pytest.mark.asyncio
async def test_a_stop_that_ends_a_process_still_alive_at_the_teardown_is_why_it_ended():
    """R219: the teardown began with the process alive (a failed start); an idle expiry ends it during the exit wait,
    so the run ended by that stop, not by a crash.
    """
    # A start that failed with its process still alive; the idle expiry terminates it while the teardown waits
    t = _ending_task(-15, was_running=False)
    t._launch = SimpleNamespace(returncode=None)
    exit_code = t._process_exit_code

    async def stopped_meanwhile():
        """The exit wait, during which the stop is recorded and ends the process."""
        t._stop_reason = 'ttl'
        t._launch.returncode = -15
        return await exit_code()

    t._process_exit_code = stopped_meanwhile
    run_log = AsyncMock()
    t._run_logs = {'dev.user-1.acme.proj-test.src-id': run_log}

    await TaskEngine._terminated(t)

    # The requested stop: no crash, the run log closed ok with the stop's reason
    assert (t._status.status, t._status.state) == ('Stopped', TASK_STATE.CANCELLED.value)
    assert t._crash is None and t.dormant_reason is None
    t._server.engine_crashed.assert_not_called()
    assert run_log.end_run.await_args.args[0] == 'ok'
    assert run_log.end_run.await_args.kwargs['reason'] == 'ttl'


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'reason, outcome',
    [('user', 'cancelled'), ('unpublished', 'cancelled'), ('ttl', 'ok'), ('shutdown', 'interrupted')],
)
async def test_a_stops_reason_decides_the_recorded_outcome(reason, outcome):
    """A start the server's own stop ended is recorded as end_live_runs records a running one: interrupted (#4532)."""
    t = _ending_task(-15, was_running=False)
    t._stop_reason = reason
    run_log = AsyncMock()
    t._run_logs = {'dev.user-1.acme.proj-test.src-id': run_log}

    await TaskEngine._terminated(t)

    run_log.end_run.assert_awaited_once()
    assert run_log.end_run.await_args.args[0] == outcome
    assert run_log.end_run.await_args.kwargs['reason'] == reason


def _console(t):
    """The console lines the engine itself sent for the run."""
    return [
        call.args[1]['body']['output']
        for call in t._forward_task_event.await_args_list
        if call.args[1].get('event') == 'output'
    ]


@pytest.mark.asyncio
async def test_a_crash_the_engine_did_not_report_reaches_the_console():
    """A process ended by a crash signal with no >EXIT gets its console line from the server, through the engine-level route."""
    import signal as signal_module

    t = _ending_task(-int(signal_module.SIGSEGV))
    await TaskEngine._terminated(t)
    assert t._status.status == 'Stopped unexpectedly'
    assert _console(t) == [f'Unexpected termination: SIGSEGV (code {int(signal_module.SIGSEGV)})\n']


@pytest.mark.asyncio
@pytest.mark.parametrize('code', [134, 137])
async def test_a_child_process_that_exits_above_128_by_itself_is_no_signal(code):
    """A child's signal is its negative code: 128 plus a number is a container's way only (#3397)."""
    t = _ending_task(code)
    await TaskEngine._terminated(t)
    assert (t._status.status, t._status.exitCode) == ('Stopped', code)
    assert _console(t) == []


def _ending_container_task(code, oom_killed=False):
    """An engine whose task in a container or a pod ended with ``code`` and no >EXIT; its runtime lost nothing."""
    t = _ending_task(code)
    t._launcher = SimpleNamespace(isolated=True)
    t._launch = MagicMock(lost=None, oom_killed=AsyncMock(return_value=oom_killed), cleanup=AsyncMock())
    t._run_logs = {'dev.user-1.acme.proj-test.src-id': AsyncMock()}
    return t


# A container's or a pod's code is 128 plus the Linux number of the signal that ended its task, whatever the engine's
# platform: a Windows engine's Python knows no signal 9 and calls SIGABRT 22. Measured: docker and Kubernetes give 137
# for an OOM kill and for a SIGKILL from outside, 134 for abort() (#3397)
@pytest.mark.asyncio
@pytest.mark.parametrize(
    'code, crash',
    [
        (137, 'SIGKILL (code 9)'),
        (134, 'SIGABRT (code 6)'),
        (139, 'SIGSEGV (code 11)'),
        (135, 'SIGBUS (code 7)'),
        (136, 'SIGFPE (code 8)'),
        (132, 'SIGILL (code 4)'),
    ],
)
async def test_a_container_task_a_crash_signal_ended_stopped_unexpectedly(code, crash):
    t = _ending_container_task(code)
    run_log = t._run_logs['dev.user-1.acme.proj-test.src-id']
    await TaskEngine._terminated(t)
    # The container's own code stays on record
    assert (t._status.status, t._status.exitCode, t._status.exitMessage) == (
        'Stopped unexpectedly',
        code,
        'Stopped unexpectedly',
    )
    assert run_log.end_run.await_args.args[0] == 'error'
    assert _console(t) == [f'Unexpected termination: {crash}\n']


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'code, crash, status, sentence',
    [
        (
            137,
            "SIGKILL (code 9): the kernel's out-of-memory killer ended the task (OOMKilled)",
            'Ran out of memory',
            SHARED_EXIT_OUT_OF_MEMORY,
        ),
        # The killer sends SIGKILL only: a reason the pod gives beside another signal is about another process
        (134, 'SIGABRT (code 6)', 'Stopped unexpectedly', SHARED_EXIT_CRASHED),
    ],
)
async def test_a_container_task_the_out_of_memory_killer_ended_says_so(code, crash, status, sentence):
    t = _ending_container_task(code, oom_killed=True)
    await TaskEngine._terminated(t)
    # The owner of a private engine, then a holder of a shared one
    assert t._status.status == TaskEngine.holder_exit_text(t) == status
    t.shared = True
    assert TaskEngine.holder_exit_text(t) == sentence
    assert _console(t) == [f'Unexpected termination: {crash}\n']
    assert t._launch.oom_killed.await_count == (code == 137)


@pytest.mark.asyncio
async def test_a_run_that_could_not_install_its_nodes_says_so():
    """The owner reads the run's own words; a holder of a shared engine reads which kind of failure it was."""
    t = _ending_task(1, was_running=False)
    t._run_logs = {}
    t._status.warnings = [_REFUSAL]
    t.platform_nodes = {'rocketride.qa': 1}
    await TaskEngine._terminated(t)
    said = 'Refusing to run: rocketride.qa cannot be installed with the engine: × No solution'
    assert TaskEngine.holder_exit_text(t) == said
    t.shared = True
    assert TaskEngine.holder_exit_text(t) == SHARED_EXIT_NOT_INSTALLED


@pytest.mark.asyncio
@pytest.mark.parametrize('code', [143, 130, 1, 255])
async def test_a_container_task_no_crash_signal_ended_stopped(code):
    """SIGTERM and SIGINT, the engine's own exit 1, and a node's os._exit(-1), which is 255 and no signal."""
    t = _ending_container_task(code)
    await TaskEngine._terminated(t)
    assert (t._status.status, t._status.exitCode) == ('Stopped', code)
    assert _console(t) == []


@pytest.mark.asyncio
@pytest.mark.parametrize('stop_reason, killed', [('user', False), (None, True)], ids=['stop', 'engines-own-kill'])
async def test_a_container_task_the_engine_ended_is_not_asked_about_memory(stop_reason, killed):
    t = _ending_container_task(137, oom_killed=True)
    t._stop_reason = stop_reason
    t._process_killed = killed
    await TaskEngine._terminated(t)
    assert t._status.status == 'Stopped'
    assert _console(t) == []
    t._launch.oom_killed.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_container_task_that_left_with_0_and_no_report_was_cut_off():
    """A task reports every end it reaches; with its input closed it leaves with 0 and no word."""
    t = _ending_task(0)
    t._launcher = SimpleNamespace(isolated=True)
    run_log = AsyncMock()
    t._run_logs = {'dev.user-1.acme.proj-test.src-id': run_log}
    await TaskEngine._terminated(t)
    assert (t._status.status, t._status.exitCode, t._status.exitMessage) == (
        'Stopped unexpectedly',
        1,
        'Stopped unexpectedly',
    )
    assert run_log.end_run.await_args.args[0] == 'error'
    said = [str(call) for call in t._forward_task_event.await_args_list]
    assert any('Unexpected termination: the task ended without reporting its end' in line for line in said)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'isolated, reported, stop_reason, status, outcome',
    [
        # It said >EXIT itself: the 0 is its own end
        (True, True, None, 'Completed', 'ok'),
        # The engine stopped it
        (True, False, 'user', 'Stopped', 'cancelled'),
        # No CLI process stands between a child process and the engine
        (False, False, None, 'Completed', 'ok'),
    ],
    ids=['reported-its-end', 'stopped-by-the-engine', 'child-process'],
)
async def test_an_exit_code_0_with_a_known_reason_is_no_cut_off(isolated, reported, stop_reason, status, outcome):
    t = _ending_task(0)
    t._launcher = SimpleNamespace(isolated=isolated)
    t._stop_reason = stop_reason
    run_log = AsyncMock()
    t._run_logs = {'dev.user-1.acme.proj-test.src-id': run_log}
    if reported:
        await TaskEngine.on_event(t, {'type': 'event', 'event': 'apaevt_exit', 'body': {'exitCode': 0, 'message': ''}})
    await TaskEngine._terminated(t)
    assert (t._status.status, t._status.exitCode) == (status, 0)
    assert run_log.end_run.await_args.args[0] == outcome
    assert not any('Unexpected termination' in str(call) for call in t._forward_task_event.await_args_list)


@pytest.mark.asyncio
async def test_a_task_its_runtime_lost_ends_as_stopped_unexpectedly():
    """The runtime says what it saw; the engine's own kill of what was left does not make that a stop."""
    lost = 'what the runtime saw of the task'
    t = _ending_task(-9)
    t._launch = MagicMock(lost=lost, cleanup=AsyncMock())
    t._process_killed = True
    run_log = AsyncMock()
    t._run_logs = {'dev.user-1.acme.proj-test.src-id': run_log}
    await TaskEngine._terminated(t)
    assert (t._status.status, t._status.exitCode, t._status.exitMessage) == (
        'Stopped unexpectedly',
        -9,
        'Stopped unexpectedly',
    )
    assert run_log.end_run.await_args.args[0] == 'error'
    assert any(f'Unexpected termination: {lost}' in str(call) for call in t._forward_task_event.await_args_list)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'reported, stop_reason, exit_code, outcome',
    [
        # It reported a failure of its own before its pod went: its own code stands
        (True, None, 3, 'cancelled'),
        # The engine stopped it, and deleted what was left
        (False, 'user', 0, 'cancelled'),
    ],
    ids=['reported-its-end', 'stopped-by-the-engine'],
)
async def test_what_the_runtime_saw_is_not_asked_of_a_task_that_reported_or_was_stopped(
    reported, stop_reason, exit_code, outcome
):
    t = _ending_task(-9)
    t._launch = MagicMock(lost='what the runtime saw of the task', cleanup=AsyncMock())
    t._stop_reason = stop_reason
    run_log = AsyncMock()
    t._run_logs = {'dev.user-1.acme.proj-test.src-id': run_log}
    if reported:
        await TaskEngine.on_event(
            t, {'type': 'event', 'event': 'apaevt_exit', 'body': {'exitCode': 3, 'message': 'failed'}}
        )
    await TaskEngine._terminated(t)
    assert (t._status.status, t._status.exitCode) == ('Stopped', exit_code)
    assert run_log.end_run.await_args.args[0] == outcome
    assert not any('Unexpected termination' in str(call) for call in t._forward_task_event.await_args_list)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'exit_code, reported, stop_reason, state, status',
    [
        (-6, _SEGV, None, TASK_STATE.CANCELLED, 'Stopped unexpectedly'),
        (0, None, None, TASK_STATE.COMPLETED, 'Completed'),
        (0, None, 'user', TASK_STATE.CANCELLED, 'Stopped'),
    ],
    ids=['crash', 'clean-end', 'stop'],
)
async def test_completed_is_set_with_the_end_state(exit_code, reported, stop_reason, state, status):
    """A status sent while the launch cleans up reads Stopping, not completed; the final status reads both."""
    t = _ending_task(exit_code)
    t._stop_reason = stop_reason
    if reported:
        await TaskEngine.on_event(t, {'type': 'event', 'event': 'apaevt_exit', 'body': dict(reported)})
    t._an_open_by_pipe = {}
    t._an_idle_total = t._an_idle_longest = t._an_idle_longest_at = t._an_idle_since = 0.0
    t._send_status_update = TaskEngine._send_status_update.__get__(t)
    # The periodic status loop sends while the launch is still cleaning up
    t._launch = MagicMock(lost=None, cleanup=t._send_status_update)
    await TaskEngine._terminated(t)

    sent = [
        (call.args[1]['body']['state'], call.args[1]['body']['completed'])
        for call in t._forward_task_event.await_args_list
        if call.args[1]['event'] == 'apaevt_status_update'
    ]
    stopping = (TASK_STATE.STOPPING.value, False)
    # The teardown's first status, the one during the cleanup, the final one
    assert sent == [stopping, stopping, (state.value, True)]
    assert t._status.status == status


@pytest.mark.asyncio
async def test_a_status_broadcast_carries_the_requests_not_answered_yet():
    """Every status names the requests sent to the engine's process and not answered yet."""
    t = _ending_task(0)
    t._an_open_by_pipe = {}
    t._an_idle_total = t._an_idle_longest = t._an_idle_longest_at = t._an_idle_since = 0.0
    t._data_client = SimpleNamespace(_pending_requests={1: object(), 2: object(), 3: object()})

    await TaskEngine._send_status_update(t)
    t._data_client._pending_requests.pop(1)
    await TaskEngine._send_status_update(t)

    sent = [call.args[1]['body']['requestsInFlight'] for call in t._forward_task_event.await_args_list]
    assert sent == [3, 2]


def test_a_controls_requests_in_flight_come_from_the_running_metrics():
    """A shared engine's holder reads its own count: the metrics' record of it, and 0 once the run ended."""
    t = SimpleNamespace(_task_metrics=SimpleNamespace(control_in_flight=lambda key: {'c-a': 2}.get(key, 0)))
    assert TaskEngine.control_in_flight(t, 'c-a') == 2
    assert TaskEngine.control_in_flight(t, 'c-b') == 0
    t._task_metrics = None
    assert TaskEngine.control_in_flight(t, 'c-a') == 0


@pytest.mark.asyncio
async def test_the_final_status_reads_zero_for_the_process_gauges():
    """The last status of a task reads zero for the gauges that are zero by data: the process is gone.

    The GPU fields are deprecated: the server never sets them, so they keep
    their defaults (0 and absent) in every status, the final one included.
    """
    t = _ending_task(0)
    t._status.metrics.cpu_percent = 42.0
    t._status.metrics.cpu_memory_mb = 1024.0
    t._status.requestsInFlight = 3

    await TaskEngine._terminated(t)

    final = [
        call.args[1]['body']
        for call in t._forward_task_event.await_args_list
        if call.args[1]['event'] == 'apaevt_status_update' and call.args[1]['body'].get('final')
    ]
    assert len(final) == 1, 'the final status is the last status-shaped broadcast of the task'
    assert final[0]['requestsInFlight'] == 0, 'nothing runs in a process that is gone'
    metrics = final[0]['metrics']
    assert (metrics['cpu_percent'], metrics['cpu_memory_mb']) == (0.0, 0.0)
    assert (metrics['gpu_memory_mb'], metrics['gpu_percent']) == (0.0, None), 'deprecated: never set'


# ---------------------------------------------------------------------------
# TaskData — the engine's data channel to the task
# ---------------------------------------------------------------------------


class _SilentTransport:
    """A connected transport that accepts every message and never answers."""

    def bind(self, **callbacks):
        """Accept the client's callbacks; the test drives them directly.

        Args:
            **callbacks: Handlers a real transport would call.
        """

    def is_connected(self):
        """Report the transport as open so requests are sent.

        Returns:
            bool: Always True.
        """
        return True

    async def send(self, message):
        """Swallow the message.

        Args:
            message: The DAP message that will never be answered.
        """

    def disconnect(self):
        """Nothing to close."""


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'reason, expected',
    [
        ('task exited', 'task exited'),
        (None, 'Task data connection closed'),
    ],
)
@pytest.mark.full
async def test_data_channel_disconnect_fails_pending_requests(reason, expected):
    """A request waiting on the data channel fails when the channel closes, instead of waiting forever."""
    parent = _task()
    client = TaskEngine.TaskData(parent_task=parent, channel_id='c1', module='DATA-test', transport=_SilentTransport())
    parent._data_client = client

    pending = asyncio.ensure_future(client.dap_request(command='rrext_process', arguments={'subcommand': 'open'}))
    await asyncio.sleep(0)
    assert client._pending_requests

    await client.on_disconnected(reason, has_error=True)

    with pytest.raises(ConnectionError, match=expected):
        await asyncio.wait_for(pending, timeout=1)
    assert parent._data_client is None


# ---------------------------------------------------------------------------
# The data-channel token
# ---------------------------------------------------------------------------


class _LaunchStop(Exception):
    """Raised by a stubbed launch step to end start_task early."""


def _startable_task(monkeypatch):
    """Build a Task that start_task can drive up to the subprocess launch.

    The task runs the real subprocess runtime, whose launch is stubbed:
    ``create_subprocess_exec`` records its arguments and raises
    ``_LaunchStop``, so no process starts.

    Args:
        monkeypatch: pytest fixture.

    Returns:
        tuple: ``(task, launches)`` — ``launches`` collects ``(argv, env)``.
    """
    from ai.modules.task import task_engine

    t = _task()
    t._status = SimpleNamespace(state=TASK_STATE.NONE.value, completed=False, startTime=None)
    t._launch_args = {}
    t._check_pipeline = MagicMock()
    t._task_file_bytes = MagicMock(return_value=b'{}')
    t._is_debugging = MagicMock(return_value=False)
    t._send_status_update = AsyncMock()
    t._build_subprocess_env = AsyncMock(return_value={'PATH': '/usr/bin'})
    t._terminated = AsyncMock()
    t._server = SimpleNamespace(
        assign_port=MagicMock(return_value=20001),
        release_port=MagicMock(),
        _config={},
        next_engine_id=lambda: 1,
        node_id=1,
        # No egress proxy runs: the launch gets no egress block
        # No other engine runs
        engines={},
    )
    t._launcher = SubprocessLauncher(t._server)
    # start() creates the task data directory: one that exists, not the one next to the interpreter
    monkeypatch.setattr(SubprocessLauncher, 'task_data_path', tempfile.gettempdir())

    launches = []

    async def fake_exec(*argv, env=None, **kwargs):
        """Record the launch and stop it before any process starts."""
        launches.append((argv, env))
        raise _LaunchStop()

    monkeypatch.setattr(task_engine.asyncio, 'create_subprocess_exec', fake_exec)
    return t, launches


async def test_start_task_mints_a_fresh_token_for_every_start(monkeypatch):
    """Every start gets its own token, separate from the engine key."""
    t, _ = _startable_task(monkeypatch)
    tokens = []

    for _ in range(2):
        t._status.state = TASK_STATE.NONE.value
        with pytest.raises(_LaunchStop):
            await TaskEngine.start_task(t)
        tokens.append(t._data_token)

    assert all(len(token) >= 32 for token in tokens)
    assert tokens[0] != tokens[1]
    assert t.engine_key not in tokens


async def test_start_task_passes_only_the_token_hash_ahead_of_pipeline_args(monkeypatch):
    """The token's SHA-256 goes on argv before any pipeline arg; the token is in neither argv nor env."""
    t, launches = _startable_task(monkeypatch)
    t._launch_args = {'args': [f'--data_token_sha256={"b" * 64}']}

    with pytest.raises(_LaunchStop):
        await TaskEngine.start_task(t)

    ((argv, env),) = launches
    expected = f'--data_token_sha256={hashlib.sha256(t._data_token.encode("utf-8")).hexdigest()}'
    assert [arg for arg in argv if arg.startswith('--data_token_sha256')][0] == expected
    assert not any(t._data_token in arg for arg in argv)
    assert not any(t._data_token in value for value in env.values())


async def test_a_self_driven_engine_that_names_no_one_control_fails_its_start(monkeypatch):
    """MUST 1 (R57): with no one control to take its config from, the start fails and ends its run; nothing launches.

    A scan or a listener launched on an empty config would find nothing or
    run unconfigured; the writer (``_self_driven_configs``) refuses instead.
    """
    # An engine whose key names its owner but no control, with the real task-file writer
    t, launches = _startable_task(monkeypatch)
    t.self_driven = True
    del t._task_file_bytes

    with pytest.raises(RuntimeError, match="^Refusing to run: the source's engine names no control in its key"):
        await TaskEngine.start_task(t)

    # The start failed and ended its run before any process was launched
    assert launches == [] and t._start_failed
    t._terminated.assert_awaited_once()


async def test_data_connection_presents_the_token(monkeypatch):
    """The parent dials /task/data with its run's token on the handshake."""
    from ai.modules.task import task_engine

    transports = []

    def fake_transport(uri, **kwargs):
        """Record the URI and the handshake options; hand back a stand-in transport."""
        transports.append((uri, kwargs))
        return MagicMock(name='transport')

    client = MagicMock(name='data-client')
    client.connect = AsyncMock()
    client.dap_request = AsyncMock(return_value={'success': True})
    client.did_fail = MagicMock(return_value=False)

    monkeypatch.setattr(task_engine, 'TransportWebSocket', fake_transport)
    monkeypatch.setattr(TaskEngine, 'TaskData', MagicMock(return_value=client))

    t = _task()
    t._is_terminating = False
    t._data_lock = asyncio.Lock()
    t._data_client = None
    t._data_token = 'run-token'
    t._launch = SimpleNamespace(address='127.0.0.1:20001', returncode=None)
    t._provider = None

    await TaskEngine._send_data(t, {'command': 'apaext_process', 'arguments': {}})

    ((uri, kwargs),) = transports
    assert uri == 'ws://127.0.0.1:20001/task/data'
    assert kwargs['headers']['Authorization'] == 'Bearer run-token'
    assert kwargs['headers']['X-Channel-Id']


async def test_an_open_answered_after_a_relaunch_keeps_the_trace_prefix_of_the_launch_that_sent_it():
    """CodeRabbit (#3750, AQ8Dy): the engine relaunches while an open is out; its answer names the launch that sent it.

    On the code before, the wire traceId was built after the request's
    await, from whichever launch was current then: the old launch's
    counter came back with the new launch's prefix, and bind_tree took it
    as one of the new launch's trees.
    """
    t = _task()
    t._is_terminating = False
    t._data_lock = asyncio.Lock()
    t._provider = None
    answered = asyncio.Event()

    async def dap_request(**kwargs):
        await answered.wait()
        return {'success': True, 'body': {'traceId': 7}}

    client = MagicMock(name='data-client')
    client.dap_request = dap_request
    client.did_fail = MagicMock(return_value=False)
    t._data_client = client

    sending = asyncio.create_task(TaskEngine._send_data(t, {'command': 'apaext_process', 'arguments': {}}))
    await asyncio.sleep(0)
    t.engine_id = 2  # the engine relaunched while the open was out
    answered.set()
    response = await sending

    assert response['body']['traceId'] == '1.1.7'
    assert t._own_trace(response['body']['traceId']) is None  # never one of the new launch's trees


async def test_a_flood_of_messages_from_custom_nodes_is_held_back(monkeypatch):
    """The next message waits while too many are being handled, and past the burst for the steady rate."""
    from ai.modules.task import task_engine
    from tests.loop_sleep import patch_module_sleep

    monkeypatch.setattr(task_engine, 'CONST_CUSTOM_NODE_WS_MAX_WAITING', 2)
    monkeypatch.setattr(task_engine, 'CONST_CUSTOM_NODE_WS_BURST_SECONDS', 0.1)
    monkeypatch.setattr(task_engine, 'CONST_CUSTOM_NODE_WS_MESSAGES_PER_SECOND', 1000)
    # The module's own clock and waits, for the length of the test: a wait moves the clock, and takes no time
    now, waits, turn = [5000.0], [], asyncio.sleep

    class Clock:
        monotonic = staticmethod(lambda: now[0])
        __getattr__ = staticmethod(lambda name: getattr(time, name))

    async def sleep(delay):
        if delay:
            waits.append(delay)
            now[0] += delay
        await turn(0)

    monkeypatch.setattr(task_engine, 'time', Clock())
    patch_module_sleep(monkeypatch, task_engine, sleep)
    transport = task_engine.CustomNodeWebSocket('ws://127.0.0.1:1/task/data', headers={})
    assert transport._max_queue == 1  # what waits beside those counted here is bounded too
    for _ in range(300):  # 100 at once, 200 more at 1000 a second
        await transport._before_next_message()
    # A thousandth of a second for each of the 200 (the hundredth of the burst may wait a rounding's worth)
    assert len(waits) in (200, 201) and max(waits) == pytest.approx(0.001)
    assert sum(waits) == pytest.approx(0.2, abs=1e-6) and now[0] - 5000.0 == pytest.approx(0.2, abs=1e-6)

    async def turns():
        for _ in range(20):
            await asyncio.sleep(0)

    done = asyncio.Event()
    transport._message_tasks = {asyncio.ensure_future(done.wait()) for _ in range(2)}
    for handled in transport._message_tasks:
        handled.add_done_callback(transport._on_message_task_done)
    held = asyncio.ensure_future(transport._before_next_message())
    await turns()
    assert not held.done()
    done.set()
    await asyncio.wait_for(held, 5)

    # So does one whose bytes are too many, for as long as a handler it was passed to keeps them
    monkeypatch.setattr(task_engine, 'CONST_CUSTOM_NODE_WS_MAX_SIZE', 100)
    done.clear()

    async def receive(self, data):
        transport.handled_by(asyncio.ensure_future(done.wait()))

    monkeypatch.setattr(task_engine.TransportWebSocket, '_receive_data', receive)
    large = asyncio.ensure_future(transport._receive_data('x' * 100))
    held = asyncio.ensure_future(transport._before_next_message())
    await turns()
    assert large.done() and not held.done()
    done.set()
    await asyncio.wait_for(held, 5)


@pytest.mark.parametrize('stuck', [False, True], ids=['a-cancel-ends-it', 'a-stuck-node'])
async def test_a_request_past_its_time_limit_is_cancelled_and_only_a_stuck_one_stops_the_engine(monkeypatch, stuck):
    """Its caller is told at once that it may have run in part; the other callers of the engine keep their requests."""
    from ai.modules.task import task_engine
    from ai.modules.task.types import TaskError

    monkeypatch.setattr(task_engine, 'CONST_CUSTOM_NODE_REQUEST_TIMEOUT', 0.05)
    monkeypatch.setattr(task_engine, 'CONST_DATA_SHUTDOWN_TIMEOUT', 0.05)
    t = _task()
    t.limited = True
    t.state = EngineState.RUNNING
    t._data_lock = asyncio.Lock()
    t._provider = None
    t._server._stop_engine_now = AsyncMock()
    ending = []

    async def ttl_stop(work):
        ending.append(asyncio.ensure_future(work))

    t._server._ttl_stop = ttl_stop
    answered = asyncio.Event()
    sent = []

    async def dap_request(command, arguments, **kwargs):
        sent.append(arguments)
        if arguments['subcommand'] != 'cancel':
            await answered.wait()
        elif not stuck:
            answered.set()
        return {'success': True}

    t._data_client = MagicMock(name='data-client', dap_request=dap_request)
    stamp = {'correlationId': 'c-1'}
    request = {'command': 'rrext_process', 'arguments': {'subcommand': 'write', 'pipeId': 3, '_caller': stamp}}
    with pytest.raises(TaskError, match='over an hour') as err:
        await TaskEngine._send_data(t, request)
    assert err.value.code == TaskError.STOPPED and err.value.mayHaveRun is True

    await ending[0]
    assert sent[1] == {'subcommand': 'cancel', 'pipeId': 3, '_caller': stamp}
    assert t._server._stop_engine_now.await_count == (1 if stuck else 0)
    assert t.dormant_reason == ('timeout' if stuck else None)


async def test_data_request_without_a_token_fails_at_once(monkeypatch):
    """A request that outlived the run fails clearly, with no retries and no ``Bearer None``."""
    from ai.modules.task import task_engine

    transport = MagicMock(name='TransportWebSocket')
    monkeypatch.setattr(task_engine, 'TransportWebSocket', transport)

    t = _task()
    t._is_terminating = False
    t._data_lock = asyncio.Lock()
    t._data_client = None
    t._data_token = None
    t._launch = SimpleNamespace(address='127.0.0.1:20001', returncode=None)

    with pytest.raises(RuntimeError, match='not running'):
        await TaskEngine._send_data(t, {'command': 'apaext_process', 'arguments': {}})

    transport.assert_not_called()


async def test_data_request_before_the_launch_fails_at_once(monkeypatch):
    """A request that arrives while the runtime still starts the task has no address to dial: it fails clearly."""
    from ai.modules.task import task_engine

    transport = MagicMock(name='TransportWebSocket')
    monkeypatch.setattr(task_engine, 'TransportWebSocket', transport)

    t = _task()
    t._is_terminating = False
    t._data_lock = asyncio.Lock()
    t._data_client = None
    t._data_token = 'run-token'
    t._launch = None

    with pytest.raises(RuntimeError, match='not running'):
        await TaskEngine._send_data(t, {'command': 'apaext_process', 'arguments': {}})

    transport.assert_not_called()


# ---------------------------------------------------------------------------
# _terminated / wait_terminated
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.full
async def test_wait_terminated_returns_once_teardown_finishes():
    """wait_terminated() releases after the teardown, and only once it ran."""
    t = _task()
    t._terminated_called = False
    t._teardown_done = asyncio.Event()
    t._teardown = AsyncMock()

    waiter = asyncio.ensure_future(t.wait_terminated())
    await asyncio.sleep(0)
    assert not waiter.done()

    await t._terminated()
    await asyncio.wait_for(waiter, timeout=1)
    t._teardown.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.full
async def test_wait_terminated_releases_when_teardown_raises():
    """A failing teardown step still releases the waiters."""
    t = _task()
    t._terminated_called = False
    t._teardown_done = asyncio.Event()
    t._teardown = AsyncMock(side_effect=RuntimeError('teardown failed'))

    with pytest.raises(RuntimeError):
        await t._terminated()
    await asyncio.wait_for(t.wait_terminated(), timeout=1)


async def test_start_task_retries_a_run_log_open_that_failed_in_the_previous_run(monkeypatch):
    """A failed writer open is suppressed for ITS run only: the next launch of the engine tries again."""
    t, _ = _startable_task(monkeypatch)
    t._run_log_failed = {'dev.user-1.acme.docBrain.webhook_1'}

    with pytest.raises(_LaunchStop):
        await TaskEngine.start_task(t)

    assert t._run_log_failed == set()


@pytest.mark.parametrize(('kind', 'expected'), [('listener', True), ('scan', True)])
async def test_a_private_engines_metrics_get_its_launched_sources_kind(monkeypatch, kind, expected):
    """CodeRabbit (#3750 AQ8D2, #3767): the metrics of the engine a run launches bill its own source's run.

    A private self-driven engine bills its whole run (``own_source``),
    a listener's as a scan's.
    """
    import ai.account
    import rocketlib
    from ai.modules.task import task_engine

    t, _ = _startable_task(monkeypatch)
    t._status.name = ''
    t.shared, t.self_driven, t.app_id = False, True, ''
    t._pipeline = {'schema': 2, 'source': 'src-id', 'components': [{'id': 'src-id', 'provider': 'rocketride.discord'}]}
    control = SimpleNamespace(
        owner='=user/user-1',
        owner_id='user-1',
        project_id='proj-test',
        source='src-id',
        run_kind='dev',
        teamId='team-1',
        orgId='org-1',
        pinned_version=None,
        trigger='manual',
        userId='user-1',
        pipeline={},
        trace_level=None,
    )
    t._server.control_by_key = lambda _key: control
    t._forward_task_event = AsyncMock()
    t._status_update_loop = AsyncMock()
    monkeypatch.setattr(
        task_engine.asyncio,
        'create_subprocess_exec',
        AsyncMock(return_value=SimpleNamespace(pid=4321, returncode=None)),
    )
    monkeypatch.setattr(TaskEngine, 'TaskDbgStdio', MagicMock(return_value=SimpleNamespace(connect=AsyncMock())))
    monkeypatch.setattr(ai.account.Store, 'file_store', MagicMock())
    monkeypatch.setattr(
        task_engine, 'RunLogWriter', MagicMock(return_value=SimpleNamespace(open=AsyncMock(), chapter_begin_seq=1))
    )
    # The catalog: Discord is a source of the given kind; nothing else is known
    monkeypatch.setattr(rocketlib, 'getServiceDefinition', lambda name: None, raising=False)
    monkeypatch.setattr(
        task_engine.node_store, 'served', lambda name: {'sourceKind': kind} if name == 'rocketride.discord' else None
    )
    metrics = MagicMock()
    monkeypatch.setattr(task_engine, 'TaskMetrics', metrics)

    await TaskEngine.start_task(t)

    metrics.assert_called_once()
    assert metrics.call_args.kwargs['own_source'] is expected
    # The stubbed run started a status loop and wrote a task file: end both
    await t._status_update_task
    await t._launch.cleanup()


async def test_start_task_clears_the_previous_runs_crash_state(monkeypatch):
    """A crash, a kill by the server and a stop that gave up belong to the run they happened in: the next launch starts without them.

    A relaunch reuses the engine object. A crash left on it would refuse the next run its `Completed`
    and record `error`; a kill flag left on it would hide the next run's own crash.
    """
    t, _ = _startable_task(monkeypatch)
    t._crash = 'SIGSEGV (code 11)'
    t._process_killed = True
    t._gave_up = True

    with pytest.raises(_LaunchStop):
        await TaskEngine.start_task(t)

    assert t._crash is None
    assert t._process_killed is False
    assert t._gave_up is False


async def test_an_engine_that_ends_while_the_run_log_opens_ends_the_start(monkeypatch):
    """An engine that exits at once closes its stdout while start_task waits on a
    holder's run log, and the stdout reader starts _terminated(). The start leaves
    the state to it: no metrics, no status loop, no INITIALIZING update, no begin event.
    """
    import ai.account
    from ai.modules.task import task_engine

    t, _ = _startable_task(monkeypatch)
    t._status.name = ''
    # The control holding the engine: the start opens its continuum (one per control)
    control = SimpleNamespace(
        owner='=user/user-1',
        owner_id='user-1',
        project_id='proj-test',
        source='src-id',
        run_kind='dev',
        teamId='team-1',
        orgId='org-1',
        pinned_version=None,
        trigger='manual',
        userId='user-1',
        pipeline={},
        trace_level=None,
    )
    t._server.control_by_key = lambda key: control
    t._forward_task_event = AsyncMock()
    t._status_update_loop = AsyncMock()
    sent = []
    t._send_status_update = AsyncMock(side_effect=lambda: sent.append(t._status.state))
    spawn = AsyncMock(return_value=SimpleNamespace(pid=4321, returncode=None))
    monkeypatch.setattr(task_engine.asyncio, 'create_subprocess_exec', spawn)
    monkeypatch.setattr(TaskEngine, 'TaskDbgStdio', MagicMock(return_value=SimpleNamespace(connect=AsyncMock())))
    monkeypatch.setattr(ai.account.Store, 'file_store', MagicMock())
    opened = []

    async def open_while_the_engine_ends(**_):
        # what the stdout reader's _terminated() sets first when the engine exits now
        opened.append(t._status.state)
        t._terminated_called = True
        t._status.state = TASK_STATE.STOPPING.value

    run_log = SimpleNamespace(open=open_while_the_engine_ends, chapter_begin_seq=1)
    monkeypatch.setattr(task_engine, 'RunLogWriter', MagicMock(return_value=run_log))
    metrics = MagicMock()
    monkeypatch.setattr(task_engine, 'TaskMetrics', metrics)

    await TaskEngine.start_task(t)

    # The engine ended inside the open of the holder's run log, after the launch
    assert opened == [TASK_STATE.STARTING.value]
    spawn.assert_awaited_once()
    assert t._status.state == TASK_STATE.STOPPING.value
    metrics.assert_not_called()
    t._status_update_loop.assert_not_called()
    t._forward_task_event.assert_not_awaited()
    assert sent == [TASK_STATE.STARTING.value]
    # The stubbed _terminated() released nothing: remove the task file the runtime wrote
    await t._launch.cleanup()


@pytest.mark.parametrize(
    ('stdio', 'error'),
    [
        # The reader cannot be built: the runtime's process is not one it can read
        (MagicMock(side_effect=TypeError('DbgStdio requires an asyncio subprocess.Process instance')), TypeError),
        # The reader is built, but refuses to start before it watches the process
        (
            MagicMock(return_value=SimpleNamespace(connect=AsyncMock(side_effect=ValueError('not a process')))),
            ValueError,
        ),
    ],
    ids=['build', 'connect'],
)
async def test_a_start_whose_stdio_cannot_be_read_ends_its_run(monkeypatch, stdio, error):
    """A start that cannot read the engine's stdio fails, and its run ends through _terminated().

    The stdio reader's end is what ends a run. A start that went on without it would leave the process
    unread, and the process's exit would end nothing: the launch would keep its port, its task file and
    its egress token, and a stop would wait for an end that never comes.
    """
    from ai.modules.task import task_engine

    # An engine whose runtime launches a stand-in process. Its run ends through the real
    # _terminated(), with the teardown stubbed
    t, _ = _startable_task(monkeypatch)
    t._status.name = ''
    del t._terminated
    t._teardown = AsyncMock()
    spawn = AsyncMock(return_value=SimpleNamespace(pid=4321, returncode=None))
    monkeypatch.setattr(task_engine.asyncio, 'create_subprocess_exec', spawn)

    # The reader under test, and stand-ins for what a running engine starts after it
    monkeypatch.setattr(TaskEngine, 'TaskDbgStdio', stdio)
    metrics = MagicMock()
    monkeypatch.setattr(task_engine, 'TaskMetrics', metrics)
    t._status_update_loop = AsyncMock()
    t._forward_task_event = AsyncMock()

    # The start fails with the reader's own error, after the process was launched
    with pytest.raises(error):
        await TaskEngine.start_task(t)
    spawn.assert_awaited_once()

    # The run ended as a failed start: the teardown ran, once (it is what tells the doors of the end)
    assert t._start_failed is True
    t._teardown.assert_awaited_once()

    # Nothing of a running engine was started: no metrics, no status loop, no begin event
    metrics.assert_not_called()
    t._status_update_loop.assert_not_called()
    t._forward_task_event.assert_not_awaited()

    # The stubbed teardown released nothing: remove the task file the runtime wrote
    await t._launch.cleanup()


def _reader_parent() -> tuple:
    """A stand-in engine for a stdio reader: what its start-failure mark was each time the reader ended the run."""
    parent = SimpleNamespace(_start_failed=False, _debug_stdio=None, limited=False)
    marks: list = []
    ended = asyncio.Event()

    async def terminated():
        """The run's end, noting whether the start was marked failed by then."""
        marks.append(parent._start_failed)
        ended.set()

    parent._terminated = terminated
    return parent, marks, ended


@pytest.mark.asyncio
async def test_a_reader_whose_connect_fails_marks_the_failed_start_before_it_ends_the_run():
    """The reader ends the run from inside connect() before it raises: the failed start is marked by then."""
    # A child with no stdout or stderr to read: the transport refuses it, ending the run, then raises
    parent, marks, _ = _reader_parent()
    process = await asyncio.create_subprocess_exec(
        sys.executable, '-c', 'pass', stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL
    )
    reader = TaskEngine.TaskDbgStdio(parent_task=parent, id='task-test', process=process)

    with pytest.raises(ConnectionError):
        await reader.connect()
    await process.wait()

    # The run ended once, the failed start marked before it did
    assert marks == [True] and not reader.connecting


@pytest.mark.asyncio
@pytest.mark.full
async def test_a_reader_whose_child_exits_0_ends_a_run_that_did_not_fail_to_start():
    """A child that exits 0 at once ends its run cleanly through the reader: nothing marks its start failed."""
    parent, marks, ended = _reader_parent()
    process = await asyncio.create_subprocess_exec(
        sys.executable, '-c', 'pass', stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    reader = TaskEngine.TaskDbgStdio(parent_task=parent, id='task-test', process=process)

    await reader.connect()
    await asyncio.wait_for(ended.wait(), 30)
    await process.wait()

    assert marks == [False] and not reader.connecting


# ---------------------------------------------------------------------------
# The metrics of a launch: who a control is, its own share, its hold
# ---------------------------------------------------------------------------


def test_usage_for_a_control_with_no_request_is_attributed_as_its_trees_are():
    """R90: a control's own attribution (the one its trees are claimed with), or None for no such control."""
    from ai.modules.task.types import TaskError

    billing = SimpleNamespace(org_id='org-1', user_id='user-1', team_id='team-1')
    control = SimpleNamespace(
        key='ctrl-1',
        billing=billing,
        address='acme.proj.src',
        rung='team',
        app_id='app-1',
        publication=lambda: ('=team/team-1', 3),
    )

    def control_by_key(key):
        if key != 'ctrl-1':
            raise TaskError(TaskError.NOT_REGISTERED, 'gone')
        return control

    t = _task()
    t._server.control_by_key = control_by_key

    usage = t._attribute_control('ctrl-1')
    assert (usage.control_key, usage.billing, usage.address, usage.rung) == ('ctrl-1', billing, 'acme.proj.src', 'team')
    assert (usage.team, usage.version, usage.app_id) == ('=team/team-1', 3, 'app-1')
    assert t._attribute_control('gone') is None


def test_a_hold_and_its_release_reach_the_launchs_metrics():
    """The metrics keep a control's entry while it holds the engine and drop it after; no metrics, nothing to tell."""
    t = _task()
    assert t.control_tokens('ctrl-1') is None  # no metrics yet
    t.acquire('ctrl-1', ttl=60, ages=True)  # before the start: nothing to tell
    t._task_metrics = MagicMock()
    t._task_metrics.control_tokens.return_value = {'total': 1.2}

    t.acquire('ctrl-1', ttl=60, ages=True)
    t.release('ctrl-1')
    t.release('ctrl-1')  # holds nothing now: nothing more to tell

    t._task_metrics.hold_control.assert_called_once_with('ctrl-1')
    t._task_metrics.release_control.assert_called_once_with('ctrl-1')
    assert t.control_tokens('ctrl-1') == {'total': 1.2}


#: A control's share of a shared engine, as ``TaskMetrics.control_tokens`` shows it
_SHARE = {
    'cpu_utilization': 0.3,
    'gpu_inference': 1.0,
    'gpu_memory': 0.0,
    'cpu_memory': 0.0,
    'custom': {'hold_time': 0.2},
    'total': 1.5,
}


@pytest.mark.asyncio
async def test_a_shared_engines_holders_keep_their_share_after_the_teardown():
    """R234: the shares the final report left outlive the metrics; each control reads its own, nobody else's."""
    t = _ending_task(0)
    t.shared = True
    metrics = MagicMock()
    metrics.stop_monitoring = AsyncMock()
    metrics.all_control_tokens.return_value = {'ctrl-a': {**_SHARE, 'custom': dict(_SHARE['custom'])}}
    t._task_metrics = metrics

    await TaskEngine._terminated(t)

    # Read once the final report was through, then the metrics went
    metrics.stop_monitoring.assert_awaited_once()
    metrics.all_control_tokens.assert_called_once_with()
    assert t._task_metrics is None
    assert t.control_tokens('ctrl-a') == _SHARE
    assert t.control_tokens('ctrl-b') is None
    # Each read is a copy: a caller that changes one changes nothing kept
    t.control_tokens('ctrl-a')['custom']['hold_time'] = 9.0
    assert t.control_tokens('ctrl-a') == _SHARE


@pytest.mark.asyncio
async def test_a_failed_final_report_still_keeps_the_shares_posted_before_it():
    """R234: a final report that raised still leaves each control the share posted before it."""
    t = _ending_task(0)
    t.shared = True
    metrics = MagicMock()
    metrics.stop_monitoring = AsyncMock(side_effect=RuntimeError('ledger down'))
    metrics.all_control_tokens.return_value = {'ctrl-a': {**_SHARE, 'custom': dict(_SHARE['custom'])}}
    t._task_metrics = metrics

    await TaskEngine._terminated(t)

    assert t._task_metrics is None and t.control_tokens('ctrl-a') == _SHARE


@pytest.mark.asyncio
@pytest.mark.parametrize('shared', [True, False], ids=['shared', 'private'])
async def test_each_holder_keeps_its_own_measured_counts_after_the_teardown(shared):
    """R520: the counts the final report left outlive the metrics as the tokens do; each control reads its own copy."""
    t = _ending_task(0)
    t.shared = shared
    metrics = MagicMock()
    metrics.stop_monitoring = AsyncMock()
    metrics.all_control_tokens.return_value = {}
    metrics.all_control_advisory.return_value = {'ctrl-a': {'llm.input:openai:gpt-4o': 1500}}
    t._task_metrics = metrics

    await TaskEngine._terminated(t)

    metrics.all_control_advisory.assert_called_once_with()
    assert t._task_metrics is None
    assert t.control_advisory('ctrl-a') == {'llm.input:openai:gpt-4o': 1500}
    assert t.control_advisory('ctrl-b') is None
    t.control_advisory('ctrl-a')['llm.input:openai:gpt-4o'] = 0
    assert t.control_advisory('ctrl-a') == {'llm.input:openai:gpt-4o': 1500}


def test_a_running_engines_counts_are_read_from_its_metrics():
    t = _ending_task(0)
    metrics = MagicMock()
    metrics.control_advisory.return_value = {'llm.output:openai:gpt-4o': 4096}
    t._task_metrics = metrics
    t._final_control_advisory = {'ctrl-a': {'llm.output:openai:gpt-4o': 1}}
    assert t.control_advisory('ctrl-a') == {'llm.output:openai:gpt-4o': 4096}
    metrics.control_advisory.assert_called_once_with('ctrl-a')


def test_a_status_routed_to_a_control_a_restart_moved_carries_none_of_this_engines_counts():
    """CodeRabbit (#3781, Aa9Ia): the live projection takes the control's own guarded counts, so a moved control sees none."""
    from ai.modules.task.task_control import TaskControl

    t = _ending_task(0)
    metrics = MagicMock()
    metrics.control_advisory.return_value = {'llm.input:openai:gpt-4o': 1500}
    t._task_metrics = metrics
    control = TaskControl()
    control.key = 'ctrl-a'
    control.task = t
    control.engine_starting = False
    t._server.control_by_key = lambda key: control

    assert t._project_status('ctrl-a', {'tokens': {}})['advisoryUsage'] == {'llm.input:openai:gpt-4o': 1500}
    control.moved_to = SimpleNamespace(key='enginehash:new')
    assert t._project_status('ctrl-a', {'tokens': {}})['advisoryUsage'] == {}


def test_a_shared_engines_status_counts_the_requests_in_flight_on_that_engine():
    """The control may run on another engine by the time a status goes out: the count is the emitting engine's own.

    Read through the control's current engine, engine A's status carried
    engine B's count.
    """
    from ai.modules.task.task_control import TaskControl

    emitting = _ending_task(0)
    emitting.shared = True
    metrics = MagicMock()
    metrics.control_in_flight.side_effect = lambda key: {'ctrl-a': 0}.get(key, 0)
    metrics.control_tokens.return_value = None
    metrics.control_advisory.return_value = {}
    emitting._task_metrics = metrics
    # The engine the control's requests go to now, with one in flight
    current = SimpleNamespace(
        dormant_reason=None,
        state=None,
        is_live=True,
        shared=True,
        control_in_flight=lambda key: 1,
        control_advisory=lambda key: {},
    )
    control = TaskControl()
    control.key = 'ctrl-a'
    control.task = current
    control.engine_starting = False
    emitting._server.control_by_key = lambda key: control

    assert emitting._project_status('ctrl-a', {'requestsInFlight': 4, 'tokens': {}})['requestsInFlight'] == 0
    # A direct read of the control's status stays the current engine's
    assert control.project_status({'requestsInFlight': 4}, shared=True)['requestsInFlight'] == 1


async def test_a_launch_that_fails_to_start_never_shows_the_last_runs_shares(monkeypatch):
    """R234: the last run's shares go at the top of start_task, before any status or await, so a launch that
    fails on its way up (here at the engine spawn) leaves no previous charges on show.
    """
    t, _ = _startable_task(monkeypatch)
    t.shared = True
    key = 'dev.user-1.acme.proj-test.src-id'
    t._final_control_tokens = {key: {**_SHARE, 'custom': dict(_SHARE['custom'])}}
    t._final_control_advisory = {key: {'llm.input:openai:gpt-4o': 1500}}
    assert t.control_tokens(key) == _SHARE

    with pytest.raises(_LaunchStop):
        await TaskEngine.start_task(t)

    assert t._final_control_tokens == {}
    assert t.control_tokens(key) is None
    # The last run's measured counts go with its shares (R520)
    assert t._final_control_advisory == {} and t.control_advisory(key) is None


async def test_the_next_launch_drops_the_last_runs_shares(monkeypatch):
    """R234: the last run's shares are shown until a launch replaces the metrics, never beside the new run's."""
    import ai.account
    from ai.modules.task import task_engine

    t, _ = _startable_task(monkeypatch)
    t._status.name = ''
    t.shared = True
    t.app_id = ''  # the metrics' identity names the app a spec run was started for
    key = 'dev.user-1.acme.proj-test.src-id'
    t._final_control_tokens = {key: {**_SHARE, 'custom': dict(_SHARE['custom'])}}
    assert t.control_tokens(key) == _SHARE  # no metrics yet: the last run's share
    control = SimpleNamespace(
        owner='=user/user-1',
        owner_id='user-1',
        project_id='proj-test',
        source='src-id',
        run_kind='dev',
        teamId='team-1',
        orgId='org-1',
        pinned_version=None,
        trigger='manual',
        userId='user-1',
        pipeline={},
        trace_level=None,
    )
    t._server.control_by_key = lambda _key: control
    t._forward_task_event = AsyncMock()
    t._status_update_loop = AsyncMock()
    monkeypatch.setattr(
        task_engine.asyncio,
        'create_subprocess_exec',
        AsyncMock(return_value=SimpleNamespace(pid=4321, returncode=None)),
    )
    monkeypatch.setattr(TaskEngine, 'TaskDbgStdio', MagicMock(return_value=SimpleNamespace(connect=AsyncMock())))
    monkeypatch.setattr(ai.account.Store, 'file_store', MagicMock())
    run_log = SimpleNamespace(open=AsyncMock(), chapter_begin_seq=1)
    monkeypatch.setattr(task_engine, 'RunLogWriter', MagicMock(return_value=run_log))
    metrics = MagicMock()
    metrics.return_value.control_tokens.return_value = None  # the new run has charged nothing yet
    monkeypatch.setattr(task_engine, 'TaskMetrics', metrics)

    await TaskEngine.start_task(t)

    metrics.assert_called_once()
    assert t._final_control_tokens == {}
    assert t.control_tokens(key) is None
    # The stubbed run started a status loop and wrote a task file: end both
    await t._status_update_task
    await t._launch.cleanup()


@pytest.mark.asyncio
async def test_an_engine_running_a_published_node_passes_exact_names_only(monkeypatch):
    """A prefix also passes credentials (HF_TOKEN, UV_INDEX_<NAME>_PASSWORD, AWS_*): a published node's engine gets none."""
    for name, value in {
        'HF_TOKEN': 'hf',
        'UV_INDEX_PRIVATE_PASSWORD': 'pw',
        'AWS_SECRET_ACCESS_KEY': 'aws',
        'ROCKETRIDE_X': 'x',
        'PATH': '/usr/bin',
        'RR_SUBPROCESS_ENV': 'HF_*,AWS_*',
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr('ai.modules.task.task_engine._is_saas_engine', lambda: False)
    t = _env_task()

    shared = await _build_env(t)
    t.nodes = {'acme.echo': {'sha256': 'sha-1', 'module': 'acme__echo', 'version': 1}}
    published = await _build_env(t)

    # Self-hosted, the opt-in prefixes pass them (ROCKETRIDE_* never passes); a published node's engine
    # passes exact names only
    assert {'HF_TOKEN', 'UV_INDEX_PRIVATE_PASSWORD', 'AWS_SECRET_ACCESS_KEY'} <= set(shared)
    assert not {'HF_TOKEN', 'UV_INDEX_PRIVATE_PASSWORD', 'AWS_SECRET_ACCESS_KEY', 'ROCKETRIDE_X'} & set(published)
    assert published['PATH'] == '/usr/bin'

    # The server hands the run no list of its published nodes: the run asks for its nodes over its data
    # channel (node_fetch). The engine running one gets no name the other does not, and no value names them
    assert set(published) <= set(shared)
    assert not [name for name, value in published.items() if 'acme__echo' in value or 'sha-1' in value]


@pytest.mark.parametrize('isolated', [False, True], ids=['subprocess', 'container'])
async def test_every_launch_is_given_a_folder_of_its_own_under_the_engines_as_its_task_sees_it(monkeypatch, isolated):
    """``<engine dir>/envs/<engine id>``: beside the engine on this host, under the image's in a container or a pod."""
    from ai.modules.task.launcher import subprocess as spawn

    t, _ = _startable_task(monkeypatch)
    ids = iter((41, 42))
    t._server.next_engine_id = lambda: next(ids)
    t._launcher = SimpleNamespace(
        isolated=isolated,
        name='docker' if isolated else 'spawn',
        task_data_path='/data',
        start=AsyncMock(side_effect=_LaunchStop()),
    )

    folders = []
    for _ in range(2):
        t._status.state = TASK_STATE.NONE.value
        with pytest.raises(_LaunchStop):
            await TaskEngine.start_task(t)
        folders.append(t._launcher.start.call_args.args[0].env_dir)

    # A restart is a new launch: a new id, a new folder
    if isolated:
        assert folders == ['/opt/rocketride/envs/41', '/opt/rocketride/envs/42']
    else:
        assert folders == [os.path.join(spawn.envs_root(), '41'), os.path.join(spawn.envs_root(), '42')]


async def test_a_runtime_masks_with_the_engine_and_a_failed_start_is_logged_masked(monkeypatch):
    """
    The runtime is handed the engine's own mask (LaunchSpec.scrub); the engine's line of a failed start is masked too.

    The runtime's mask also masks a tail that begins a held value: what it read may end inside one. The engine's line
    is masked before the teardown, which stops masking the values of a control that let go during the start.
    """
    held, left = 'placeholder-held-000001', 'placeholder-left-000002'
    credential_scrub.register_values('ctl-held', [held])
    credential_scrub.register_values('ctl-left', [left])
    try:
        t, _ = _startable_task(monkeypatch)
        t._holds = {'ctl-held': False}
        t._lingering = {'ctl-left'}
        t._terminated = AsyncMock(side_effect=t._lingering.clear)
        t._launcher = SimpleNamespace(
            isolated=True,
            name='docker',
            task_data_path='/data',
            start=AsyncMock(side_effect=RuntimeError(f'the task wrote {held} and {left}')),
        )
        with pytest.raises(RuntimeError):
            await TaskEngine.start_task(t)
        spec = t._launcher.start.call_args.args[0]
        assert spec.scrub == t.masked_cut_text
        assert spec.scrub(f'the task wrote {held} and {held[:17]}') == 'the task wrote *** and ***'
        lines = [call.args[0] for call in t.debug_message.call_args_list]
        assert "Task startup failed: RuntimeError('the task wrote *** and ***')" in lines
        assert not [line for line in lines if held in line or left in line]
    finally:
        credential_scrub.release_control('ctl-held')
        credential_scrub.release_control('ctl-left')


@pytest.mark.parametrize(
    ('into', 'masked'),
    [(8, True), (2, False)],
    ids=['a-start-long-enough-to-mask', 'a-start-too-short-to-mask'],
)
async def test_a_failed_start_masks_only_the_first_characters_of_its_error(monkeypatch, into, masked):
    """
    The engine's line of a failed start masks only the error's first ``CONST_STARTUP_FAILURE_KEPT`` characters.

    The mask runs before the teardown, on the loop that serves every other request, so its work stays small however
    large the error is (a runtime's diagnostic it passes on whole). The line says how much more there was, and a value
    the cut splits never shows: a start of it of ``MIN_TAIL`` characters or more is masked, a shorter one is left out
    with the characters before it.
    """
    held = 'placeholder-held-000001'
    credential_scrub.register_values('ctl-held', [held])
    try:
        t, _ = _startable_task(monkeypatch)
        t._holds = {'ctl-held': False}
        t._terminated = AsyncMock()
        before = 'x' * (CONST_STARTUP_FAILURE_KEPT - len("RuntimeError('") - into)
        error = RuntimeError(f'{before}{held}{"y" * 50000}')
        first = f"RuntimeError('{before}{held[:into]}"
        if masked:
            shown, more = f"RuntimeError('{before}{credential_scrub.MASK}", len(repr(error)) - len(first)
        else:
            left_out = credential_scrub.MIN_TAIL - 1
            shown, more = first[:-left_out], len(repr(error)) - len(first) + left_out
        start = AsyncMock(side_effect=error)
        t._launcher = SimpleNamespace(isolated=True, name='docker', task_data_path='/data', start=start)
        read = []

        def spy(real):
            return lambda text, keys: read.append(len(text)) or real(text, keys)

        monkeypatch.setattr(credential_scrub, 'mask', spy(credential_scrub.mask))
        monkeypatch.setattr(credential_scrub, 'mask_cut', spy(credential_scrub.mask_cut))

        with pytest.raises(RuntimeError):
            await TaskEngine.start_task(t)

        lines = [call.args[0] for call in t.debug_message.call_args_list]
        assert f'Task startup failed: {shown}... ({more} more characters not shown)' in lines
        assert max(read) <= CONST_STARTUP_FAILURE_KEPT
    finally:
        credential_scrub.release_control('ctl-held')


async def test_two_engines_that_hold_two_versions_of_one_node_both_start(monkeypatch):
    """Each launch unpacks its nodes into a folder of its own, so another run's version is in no run's way."""
    pool = {}
    folders = []
    for name, sha256, version in (('a', 'sha-1', 1), ('b', 'sha-2', 2)):
        t, launches = _startable_task(monkeypatch)
        t.nodes = {'acme.echo': {'sha256': sha256, 'module': 'acme__echo', 'version': version}}
        # One server: the same pool of engines, each launch its own id
        t._server.engines = pool
        t._server._engines_stopping = set()
        t._server.next_engine_id = lambda version=version: version
        pool[name] = t

        with pytest.raises(_LaunchStop):
            await TaskEngine.start_task(t)

        # It reached the launcher, with a folder of its own for its nodes
        ((argv, env),) = launches
        assert env['RR_ENV_DIR'].endswith(os.path.join('envs', str(version)))
        folders.append(env['RR_ENV_DIR'])
        # And it is running its version when the next engine starts the other
        t.state = EngineState.RUNNING

    assert len(set(folders)) == 2


def test_stamped_fields_clean_falls_back_when_identity_holds_secret():
    """Stamped identity or envelope strings matching a held secret bypass the already_masked fast path."""
    from ai.modules.task import credential_scrub

    key = 'ctrl-stamped-clean-test'
    secret = 'project-secret-' + 'z' * 10
    credential_scrub.register_values(key, [secret])
    try:
        assert TaskEngine._stamped_fields_clean(key, {'project_id': 'plain-project', 'output': secret}) is True
        assert TaskEngine._stamped_fields_clean(key, {'project_id': secret, 'output': 'masked'}) is False
        assert (
            TaskEngine._stamped_fields_clean(
                key,
                {'project_id': 'plain-project', 'output': 'masked'},
                {'type': 'event', 'event': 'output', '__id': secret},
            )
            is False
        )
    finally:
        credential_scrub.release_control(key)


@pytest.mark.asyncio
async def test_resolve_run_logs_prefetches_key_when_stamped_field_holds_secret(monkeypatch):
    """When an already_masked recipient fails _stamped_fields_clean, _resolve_run_logs still prefetches its org key."""
    from ai.modules.task import credential_scrub, run_log_seal

    key = 'ctrl-prefetch-secret-test'
    secret = 'stamped-secret-' + 'q' * 10
    credential_scrub.register_values(key, [secret])
    prefetched: list[str] = []
    try:
        engine = TaskEngine.__new__(TaskEngine)
        engine.debug_message = lambda _msg: None
        engine._run_logs_left = {}
        engine._run_logs_left_borrowed = {}
        ctrl = SimpleNamespace(
            id='ctrl-id',
            project_id=secret,
            source='src',
            run_kind='dev',
            teamId='',
            userId='u1',
            audience='',
            display_name='Demo',
            run_identity=lambda: {},
        )
        engine._server = SimpleNamespace(control_by_key=lambda k: ctrl)
        writer = SimpleNamespace(seal_scope=('org-prefetch', 'stream-1'), is_live=True)

        async def _run_log_for(_k):
            return writer

        engine._run_log_for = _run_log_for
        monkeypatch.setattr(run_log_seal.KEYS, 'cached', lambda _org: None)
        monkeypatch.setattr(run_log_seal.KEYS, 'for_sealing', lambda org: prefetched.append(org) or (1, b'k' * 32))

        # Clean stamped fields skip prefetch for already_masked recipients
        ctrl.project_id = 'plain-project'
        await engine._resolve_run_logs(
            [(key, None, False)],
            already_masked=frozenset({key}),
            message={'type': 'event', 'event': 'output', '__id': 'eng-1'},
            body={'output': 'masked'},
        )
        assert prefetched == []

        # Dirty stamped identity triggers org key prefetch so Step 5 seals instead of masking the stored copy
        ctrl.project_id = secret
        await engine._resolve_run_logs(
            [(key, None, False)],
            already_masked=frozenset({key}),
            message={'type': 'event', 'event': 'output', '__id': 'eng-1'},
            body={'output': 'masked'},
        )
        assert prefetched == ['org-prefetch']
    finally:
        credential_scrub.release_control(key)


@pytest.mark.asyncio
async def test_masking_failed_records_status_error_run_log_and_warning(monkeypatch):
    """R14-C11-03-b3: refusing an answer with masking_failed surfaces in status, run log, and server log."""
    from unittest.mock import AsyncMock

    import ai.modules.task.task_engine as te_mod
    from ai.modules.task import credential_scrub
    from ai.modules.task.types import TaskError

    control_key = 'dev.user-1.acme.proj-mask.webhook_1'
    secret = 'fake-mask-test-' + '0' * 12
    credential_scrub.register_values(control_key, [secret])
    try:
        t = _task(status=_make_status_for_update())
        t._is_terminating = False
        t._channel_signalled = False
        t._data_lock = asyncio.Lock()
        t._provider = 'rocketride.webhook'
        t._holds = {control_key: True}
        t.shared = False
        t._launch = object()
        t._data_token = 'tok'

        # An answer the masking walk cannot finish (a container that holds itself) must be refused, never sent
        cyclic_body = {'text': f'key={secret}'}
        cyclic_body['self'] = cyclic_body
        data_client = MagicMock()
        data_client.dap_request = AsyncMock(return_value={'success': True, 'body': cyclic_body})
        data_client.did_fail = MagicMock(return_value=False)
        t._data_client = data_client

        forwarded = []
        warnings_logged = []

        async def _fake_forward(event_type, message, **kwargs):
            forwarded.append((event_type, message))

        t._forward_task_event = _fake_forward
        monkeypatch.setattr(te_mod, 'warning', lambda msg: warnings_logged.append(msg))

        with pytest.raises(TaskError) as exc_info:
            await TaskEngine._send_data(
                t,
                {
                    'command': 'rrext_process',
                    'arguments': {'subcommand': 'process', '_caller': {'controlId': control_key}},
                },
            )

        assert exc_info.value.code == credential_scrub.MASKING_FAILED
        assert 'masking_failed' in str(exc_info.value)
        assert secret not in str(exc_info.value)

        # Status records the refusal error
        assert len(t._status.errors) == 1
        assert 'masking_failed' in t._status.errors[0]
        assert secret not in t._status.errors[0]

        # Run log / watcher event is forwarded
        assert len(forwarded) == 1
        assert forwarded[0][1]['event'] == 'apaevt_status_error'
        assert 'could not be masked' in forwarded[0][1]['body']['message']

        # Server log records a warning without the secret
        assert len(warnings_logged) == 1
        assert 'masking_failed' in warnings_logged[0]
        assert secret not in warnings_logged[0]
    finally:
        credential_scrub.release_control(control_key)


@pytest.mark.asyncio
async def test_masking_failed_on_shared_engine_emits_ops_without_touching_shared_status(monkeypatch):
    """R14-C11-03-b3: on a shared engine, masking_failed logs warning + ops and does not pollute shared status."""
    from unittest.mock import AsyncMock

    import ai.modules.task.task_engine as te_mod
    from ai.modules.task import credential_scrub
    from ai.modules.task.types import TaskError

    control_key = 'deploy.team-1.acme.proj-shared.webhook_1'
    secret = 'fake-shared-test-' + '0' * 12
    credential_scrub.register_values(control_key, [secret])
    try:
        t = _task(status=_make_status_for_update())
        t._is_terminating = False
        t._channel_signalled = False
        t._data_lock = asyncio.Lock()
        t._provider = 'rocketride.webhook'
        t._holds = {control_key: True}
        t.shared = True
        t._launch = object()
        t._data_token = 'tok'

        # An answer the masking walk cannot finish (a container that holds itself) must be refused, never sent
        cyclic_body = {'text': f'key={secret}'}
        cyclic_body['self'] = cyclic_body
        data_client = MagicMock()
        data_client.dap_request = AsyncMock(return_value={'success': True, 'body': cyclic_body})
        data_client.did_fail = MagicMock(return_value=False)
        t._data_client = data_client

        ops_emitted = []
        warnings_logged = []
        t._emit_ops = AsyncMock(side_effect=lambda name, body: ops_emitted.append((name, body)))
        monkeypatch.setattr(te_mod, 'warning', lambda msg: warnings_logged.append(msg))

        with pytest.raises(TaskError) as exc_info:
            await TaskEngine._send_data(
                t,
                {
                    'command': 'rrext_process',
                    'arguments': {'subcommand': 'process', '_caller': {'controlId': control_key}},
                },
            )

        assert exc_info.value.code == credential_scrub.MASKING_FAILED
        assert t._status.errors == []
        assert len(ops_emitted) == 1
        assert ops_emitted[0][0] == credential_scrub.MASKING_FAILED
        assert ops_emitted[0][1]['controlId'] == control_key
        assert len(warnings_logged) == 1 and secret not in warnings_logged[0]
    finally:
        credential_scrub.release_control(control_key)


@pytest.mark.asyncio
async def test_start_task_wraps_os_launch_error_as_engine_start_failed_without_host_path(monkeypatch):
    """R14-C11-06-b1: an OSError from launcher.start logs full details and raises TASK_ENGINE_START_FAILED without host path."""
    import ai.modules.task.task_engine as te_mod
    from ai.modules.task.types import TaskError

    t, _launches = _startable_task(monkeypatch)
    secret_path = '/srv/internal/host/server/engine'
    t._launcher.start = AsyncMock(side_effect=PermissionError(13, 'Permission denied', secret_path))
    warnings_logged = []
    monkeypatch.setattr(te_mod, 'warning', lambda msg: warnings_logged.append(msg))

    with pytest.raises(TaskError) as exc_info:
        await TaskEngine.start_task(t)

    assert exc_info.value.code == TaskError.ENGINE_START_FAILED
    assert exc_info.value.engineKey == t.engine_key
    assert 'Permission denied' in str(exc_info.value)
    assert secret_path not in str(exc_info.value)
    assert 'Errno' not in str(exc_info.value)
    assert len(warnings_logged) == 1
    assert secret_path in warnings_logged[0]


@pytest.mark.asyncio
@pytest.mark.parametrize('hosted', [True, False])
async def test_a_custom_node_container_that_does_not_start_is_told_in_plain_words(monkeypatch, hosted):
    """On the hosted engine the runtime's own error goes to the log only; elsewhere the caller is who can act on it."""
    import ai.modules.task.task_engine as te_mod
    from ai.modules.task.types import TaskError

    t, _launches = _startable_task(monkeypatch)
    t.nodes = {'acme.echo': {'sha256': 'sha-1', 'module': 'acme__echo', 'version': 1}}
    start = AsyncMock(side_effect=RuntimeError('No usable docker daemon at /srv/docker.sock'))
    t._launcher = SimpleNamespace(isolated=True, name='docker', task_data_path='/data', start=start)
    logged = []
    monkeypatch.setattr(te_mod, 'warning', logged.append)
    monkeypatch.setattr(te_mod, '_is_saas_engine', lambda: hosted)

    if not hosted:
        with pytest.raises(RuntimeError, match='/srv/docker.sock'):
            await TaskEngine.start_task(t)
        return
    with pytest.raises(TaskError) as refused:
        await TaskEngine.start_task(t)

    assert start.call_args.args[0].custom_nodes is True
    assert (refused.value.code, refused.value.reason) == (TaskError.ENGINE_UNAVAILABLE, 'custom_node_start_failed')
    assert 'docker' not in str(refused.value)
    assert any('/srv/docker.sock' in line for line in logged)
    assert 'Nothing ran' in str(refused.value) and 'mayHaveRun' not in refused.value.wire_fields()


@pytest.mark.asyncio
@pytest.mark.parametrize('self_driven', [True, False])
async def test_a_custom_node_start_that_fails_after_the_hand_over_does_not_say_nothing_ran(monkeypatch, self_driven):
    """A source that runs by itself works from the hand-over on: its failed start may have run in part."""
    import ai.modules.task.task_engine as te_mod
    from ai.modules.task.types import TaskError

    t, _launches = _startable_task(monkeypatch)
    t.nodes = {'acme.echo': {'sha256': 'sha-1', 'module': 'acme__echo', 'version': 1}}
    t.self_driven = self_driven

    async def start(spec):
        spec.hand_over()
        raise RuntimeError('the container went away')

    t._launcher = SimpleNamespace(isolated=True, name='docker', task_data_path='/data', start=start)
    monkeypatch.setattr(te_mod, 'warning', MagicMock())
    monkeypatch.setattr(te_mod, '_is_saas_engine', lambda: True)

    with pytest.raises(TaskError) as refused:
        await TaskEngine.start_task(t)

    assert refused.value.reason == 'custom_node_start_failed'
    assert ('It may have run in part' in str(refused.value)) is self_driven
    assert ('Nothing ran' in str(refused.value)) is not self_driven
    assert refused.value.wire_fields().get('mayHaveRun') == (True if self_driven else None)


@pytest.mark.asyncio
async def test_start_task_masks_holder_value_in_os_launch_error_warning(monkeypatch):
    """R14-C11-06-b1: the launch-failure warning is masked, before the teardown lets go of the holder's values."""
    import ai.modules.task.task_engine as te_mod
    from ai.modules.task import credential_scrub
    from ai.modules.task.types import TaskError

    control_key = 'dev.user-1.acme.proj-launch.webhook_1'
    secret = 'fake-launch-test-' + '0' * 12
    secret_path = '/srv/internal/host/server/engine'
    credential_scrub.register_values(control_key, [secret])
    try:
        t, _launches = _startable_task(monkeypatch)
        t._holds = {control_key: True}
        t._lingering = {}

        async def _teardown():
            # The teardown ends the output, which lets go of the controls that left meanwhile
            t._holds = {}
            credential_scrub.release_control(control_key)

        t._terminated = AsyncMock(side_effect=_teardown)
        t._launcher.start = AsyncMock(side_effect=ConnectionError(13, f'Stdio connect failed: {secret}', secret_path))
        warnings_logged = []
        monkeypatch.setattr(te_mod, 'warning', lambda msg: warnings_logged.append(msg))

        with pytest.raises(TaskError) as exc_info:
            await TaskEngine.start_task(t)

        assert exc_info.value.code == TaskError.ENGINE_START_FAILED
        t._terminated.assert_awaited_once()
        assert len(warnings_logged) == 1
        assert secret not in warnings_logged[0]
        assert credential_scrub.MASK in warnings_logged[0]
        assert secret_path in warnings_logged[0]
    finally:
        credential_scrub.release_control(control_key)
