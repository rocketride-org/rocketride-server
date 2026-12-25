# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Every engine refuses a pipeline holding the engine's ``$ENV[...]`` macro.

The engine expands every string of a task's JSON with its macro table
(engLib/task/core/execute.cpp executeTask: value.expandTree), and a string that
starts with ``$ENV[NAME]`` becomes the task process's value of NAME
(engine-core apLib/util/Vars.hpp expandEnvInplace). On a hosted engine that is
whatever the platform left in a task's environment, on a self-hosted one the
operator's, and a pipeline reads neither: the server refuses such a pipeline at
every start and at validate, on every engine, naming the component and the
field, never the value. The check is wider than the engine's trigger so it is never
narrower: any case, anywhere in a key or a value, at any depth, with each of
the engine's ``%name%`` macros able to stand for any text (it is substituted
first: an empty one, or ``%trace%`` holding the --trace value a pipeline
chose, could complete ``$ENV[``). The engine's own refusal of a task file that
reaches it without the server (below) is still the hosted engine's only.
"""

from __future__ import annotations

import os

import pytest

from ai.modules.task.pipeline import ENGINE_ENV_MACRO_REFUSED, _holds_engine_env_macro, engine_env_macro_errors

#: A value the engine would expand into the platform's key.
_MACRO = '$ENV[ROCKETRIDE_OPENAI_KEY]'


def _pipeline(config):
    """One component holding ``config``."""
    return {'schema': 2, 'components': [{'id': 'llm_1', 'provider': 'rocketride.llm_openai', 'config': config}]}


@pytest.mark.parametrize(
    'config, path',
    [
        ({'apikey': _MACRO}, 'config.apikey'),
        # The comma-separated list form
        ({'apikey': '$ENV[ROCKETRIDE_OPENAI_KEY,ROCKETRIDE_QDRANT_APIKEY]'}, 'config.apikey'),
        # Inside an array, at depth (a tool_http_request header)
        ({'headers': [{'name': 'Authorization', 'value': _MACRO}]}, 'config.headers[0].value'),
        # Inside a nested mapping
        ({'auth': {'token': _MACRO}}, 'config.auth.token'),
        # Wider than the engine: any case, leading text, an empty %macro% in front of it
        ({'apikey': '$env[ROCKETRIDE_OPENAI_KEY]'}, 'config.apikey'),
        ({'apikey': ' ' + _MACRO}, 'config.apikey'),
        ({'apikey': '%trace%' + _MACRO}, 'config.apikey'),
        ({'apikey': '$EN%x%V[ROCKETRIDE_OPENAI_KEY]'}, 'config.apikey'),
        # Split by macros that stand for text: none of these holds $ENV[ as written, or with its macros removed
        ({'apikey': '$%trace%[ROCKETRIDE_OPENAI_KEY]'}, 'config.apikey'),
        ({'apikey': '%trace%ENV[ROCKETRIDE_OPENAI_KEY]'}, 'config.apikey'),
        ({'apikey': '$E%x%V[ROCKETRIDE_OPENAI_KEY]'}, 'config.apikey'),
        ({'apikey': '$%a%%b%[ROCKETRIDE_OPENAI_KEY]'}, 'config.apikey'),
        # A key as well as a value, named by its position in its mapping, never its text
        ({_MACRO: 'x'}, 'config.<key 0>'),
    ],
)
def test_every_form_of_the_macro_is_found_and_named_by_its_place_never_its_value(config, path):
    errors = engine_env_macro_errors(_pipeline(config))

    assert errors and errors[0]['id'] == 'llm_1'
    assert errors[0]['message'] == ENGINE_ENV_MACRO_REFUSED.format(where=f'llm_1: {path}')
    assert 'ROCKETRIDE_OPENAI_KEY]' not in errors[0]['message'].replace(path, '')


def test_a_value_under_a_key_holding_the_macro_is_named_by_the_keys_position_never_its_text():
    """A key that holds the macro is ``<key N>`` in its own entry and in the path of everything under it."""
    errors = engine_env_macro_errors(_pipeline({'model': 'gpt', _MACRO: {'token': _MACRO}}))

    assert [error['message'] for error in errors] == [
        ENGINE_ENV_MACRO_REFUSED.format(where='llm_1: config.<key 1>'),
        ENGINE_ENV_MACRO_REFUSED.format(where='llm_1: config.<key 1>.token'),
    ]
    assert all('ROCKETRIDE_OPENAI_KEY' not in error['message'] for error in errors)


def test_the_pipelines_own_fields_are_read_too():
    errors = engine_env_macro_errors({'schema': 2, 'name': _MACRO, 'components': []})

    assert [error['id'] for error in errors] == ['pipeline']


@pytest.mark.parametrize(
    'config',
    [
        # Not the macro: text this check passes, and nothing fills (test_placeholders_as_text.py)
        {'apikey': '${ROCKETRIDE_OPENAI_KEY}'},
        {'apikey': 'sk-literal', 'path': '%execPath%/models', 'note': 'costs $5 per run'},
        {'headers': [{'name': 'X', 'value': 'ENV[not a macro]'}]},
        {'note': 'costs 5%', 'ratio': 'a%b', 'both': '50% of 20%'},
    ],
)
def test_a_pipeline_without_the_macro_passes(config):
    assert engine_env_macro_errors(_pipeline(config)) == []


@pytest.mark.parametrize(
    ('text', 'values'),
    [
        # %trace% is the --trace value (engLib/core/init.cpp:136): a pipeline's own --trace=ENV, say
        ('$%trace%[ROCKETRIDE_DB_DSNS]', {'trace': 'ENV'}),
        ('%trace%ENV[ROCKETRIDE_DB_DSNS]', {'trace': '$'}),
        ('$E%x%V[ROCKETRIDE_DB_DSNS]', {'x': 'N'}),
        ('$%a%%b%[ROCKETRIDE_DB_DSNS]', {'a': 'E', 'b': 'NV'}),
    ],
)
def test_a_macro_completed_by_a_variable_with_a_value_is_refused(text, values):
    """With the values substituted, as the engine does before it looks (Vars.hpp expandInplace), each text starts
    with $ENV[: the check refuses the text as written, before any value is known.
    """
    expanded = text
    for name, value in values.items():
        expanded = expanded.replace(f'%{name}%', value)
    assert expanded.startswith('$ENV[')

    assert _holds_engine_env_macro(text) is True
    assert engine_env_macro_errors(_pipeline({'dsn': text})) != []


@pytest.mark.parametrize('text', ['%execPath%/models', 'costs 5%', 'a%b', '%cwd%\\data', 'ENV[x]', '$ENV'])
def test_text_that_cannot_spell_the_macro_passes(text):
    """Neither the text's own characters nor any value of its macros can make it start with $ENV[ (a macro's value
    would have to hold all of $ENV[ itself, which the one value a pipeline chooses, %trace%, never may).
    """
    assert _holds_engine_env_macro(text) is False


@pytest.mark.full
def test_a_long_run_of_macros_is_read_in_linear_time():
    """A tenant's text is read at validate and at every start: 20,000 macros, with and without the macro after them,
    are read at once (as written, the spellings backtracked cubically: 2,000 macros took 20 s).
    """
    import time

    start = time.perf_counter()
    assert _holds_engine_env_macro('%%' * 20000) is False
    assert _holds_engine_env_macro('%%' * 20000 + '[x]') is True
    assert time.perf_counter() - start < 1.0


@pytest.mark.full
def test_large_plain_and_macro_bearing_strings_are_scanned_without_regex_stall():
    """Regression for R07-C07-01-b2: 10 MB plain text and macro-bearing strings do not stall the event loop."""
    import time

    plain_10mb = ('The quick brown fox jumps over the lazy dog. ' * 250_000)[: 10 * 1024 * 1024]
    single_pct_10mb = '50% ' + plain_10mb
    plain_with_macro_10mb = plain_10mb + '$ENV[X]'
    dollar_macro_10mb = '$' * 9_999_990 + 'x%%'
    sep_macro = '%%x' * 500_000

    start = time.perf_counter()
    assert _holds_engine_env_macro(plain_10mb) is False
    assert _holds_engine_env_macro(single_pct_10mb) is False
    assert _holds_engine_env_macro(dollar_macro_10mb) is False
    assert _holds_engine_env_macro(sep_macro) is False
    assert _holds_engine_env_macro(plain_with_macro_10mb) is True
    assert _holds_engine_env_macro('\x00[x]') is True
    assert time.perf_counter() - start < 1.0


@pytest.mark.parametrize('text', ['%a%e%b%', '%a%nv%b%', '$env%a%', '%a%nv['])
def test_prefix_suffix_and_interior_macro_needle_shapes_are_refused(text):
    assert _holds_engine_env_macro(text) is True


@pytest.mark.parametrize('saas', [True, False])
def test_every_engine_refuses_the_macro_at_start(monkeypatch, saas):
    import rocketlib

    import ai.modules.task.task_engine as engine

    monkeypatch.setattr(engine, '_is_saas_engine', lambda: saas)
    monkeypatch.setattr(rocketlib, 'getServiceDefinition', lambda provider: {'path': f'nodes.{provider}'})
    monkeypatch.setattr(engine, 'saas_pipeline_violation', lambda *args, **kwargs: None)

    refusal = engine.hosted_refusal(_pipeline({'apikey': _MACRO}), environ={})

    # The same sentence, hosted or self-hosted, naming the place and never the value
    assert refusal == ENGINE_ENV_MACRO_REFUSED.format(where='llm_1: config.apikey')
    assert 'no engine takes one' in refusal and 'hosted' not in refusal


@pytest.mark.parametrize('saas', [True, False])
def test_a_pipeline_without_the_macro_passes_on_every_engine(monkeypatch, saas):
    import rocketlib

    import ai.modules.task.task_engine as engine

    monkeypatch.setattr(engine, '_is_saas_engine', lambda: saas)
    monkeypatch.setattr(rocketlib, 'getServiceDefinition', lambda provider: {'path': f'nodes.{provider}'})
    monkeypatch.setattr(engine, 'saas_pipeline_violation', lambda *args, **kwargs: None)

    assert engine.hosted_refusal(_pipeline({'apikey': 'sk-plain'}), environ={}) is None


@pytest.mark.parametrize('saas', [True, False])
@pytest.mark.parametrize('arg', ['--trace=$ENV[HOME]', '--foo=$env[X]', '$ENV[PATH]'])
def test_every_engine_refuses_a_pipeline_argument_holding_the_macro(arg, saas):
    from ai.modules.task.task_engine import hosted_pipeline_args_refusal, pipeline_args_macro_refusal

    check = hosted_pipeline_args_refusal if saas else pipeline_args_macro_refusal
    refusal = check(['--trace=debugOut', arg])

    assert refusal is not None and 'holds $ENV[...]' in refusal and 'no engine takes one' in refusal
    assert 'HOME' not in refusal and 'PATH' not in refusal


def test_a_self_hosted_engine_takes_any_other_pipeline_argument():
    """Only the macro part of the arguments policy reaches a self-hosted engine: its other options pass as before."""
    from ai.modules.task.task_engine import pipeline_args_macro_refusal

    assert pipeline_args_macro_refusal(['--trace=anything', '--paths.data=/x', 'other.task']) is None


@pytest.mark.parametrize('saas', [True, False])
def test_oversized_pipeline_arguments_are_refused_before_macro_scan_or_exec(saas):
    """Regression for R07-C07-02-b3: huge args or too many empty args fail cleanly without stalling or leaking paths."""
    from ai.modules.task.task_engine import (
        CONST_PIPELINE_ARGS_MAX_BYTES,
        CONST_PIPELINE_ARGS_MAX_COUNT,
        hosted_pipeline_args_refusal,
        pipeline_arg_refusal,
        pipeline_args_macro_refusal,
    )

    check = hosted_pipeline_args_refusal if saas else pipeline_args_macro_refusal
    huge = '--trace=' + 'a' * (CONST_PIPELINE_ARGS_MAX_BYTES + 1)
    refusal = check([huge])
    assert refusal is not None
    assert str(CONST_PIPELINE_ARGS_MAX_BYTES) in refusal
    assert 'aaaa' not in refusal

    # Single-token helper used by HTTP /task/exec also enforces the byte cap
    single_refusal = pipeline_arg_refusal(huge)
    assert single_refusal is not None
    assert str(CONST_PIPELINE_ARGS_MAX_BYTES) in single_refusal

    # Split across multiple individually valid args exceeding the aggregate byte cap
    valid_levels = ','.join(['debugOut'] * (CONST_PIPELINE_ARGS_MAX_BYTES // 18 + 2))
    half = f'--trace={valid_levels}'
    assert len(half.encode('utf-8')) <= CONST_PIPELINE_ARGS_MAX_BYTES
    assert len(half.encode('utf-8')) * 2 > CONST_PIPELINE_ARGS_MAX_BYTES
    agg_refusal = check([half, half])
    assert agg_refusal is not None and str(CONST_PIPELINE_ARGS_MAX_BYTES) in agg_refusal

    # Many empty args exceeding the count cap (otherwise bypasses byte cap and triggers E2BIG)
    too_many = check('' for _ in range(CONST_PIPELINE_ARGS_MAX_COUNT + 5))
    assert too_many is not None
    assert str(CONST_PIPELINE_ARGS_MAX_COUNT) in too_many

    # Single string containing >256 shell-split tokens also trips the token count cap
    packed = ' '.join(['--trace=Error'] * (CONST_PIPELINE_ARGS_MAX_COUNT + 1))
    assert len(packed.encode('utf-8')) <= CONST_PIPELINE_ARGS_MAX_BYTES
    packed_refusal = check([packed])
    assert packed_refusal is not None and str(CONST_PIPELINE_ARGS_MAX_COUNT) in packed_refusal

    # Within cap is not refused on size
    if not saas:
        at_cap = '--trace=' + 'a' * (CONST_PIPELINE_ARGS_MAX_BYTES - len('--trace='))
        assert check([at_cap]) is None


@pytest.mark.asyncio
async def test_prechecked_flags_skip_duplicate_refusal_once_and_escalate_on_shared_host(monkeypatch):
    """Regression for R07-C07-02-b3: prechecked_hosted/args avoid double scans yet enforce shared-host escalation."""
    from unittest.mock import AsyncMock, MagicMock

    import ai.modules.task.task_engine as engine_mod

    hosted_calls = []
    args_macro_calls = []
    hosted_args_calls = []

    monkeypatch.setattr(engine_mod, 'hosted_refusal', lambda pipe, **kw: hosted_calls.append(pipe) or None)
    monkeypatch.setattr(
        engine_mod, 'pipeline_args_macro_refusal', lambda args: args_macro_calls.append(list(args)) or None
    )
    monkeypatch.setattr(
        engine_mod,
        'hosted_pipeline_args_refusal',
        lambda args: hosted_args_calls.append(list(args)) or 'hosted-args-refused',
    )
    monkeypatch.setattr(engine_mod, '_is_saas_engine', lambda: False)

    class _StopAfterChecks(RuntimeError):
        pass

    def _make_engine(*, prechecked_hosted, prechecked_args, shares_host):
        server = MagicMock()
        server._config = {}
        server.next_engine_id.return_value = 1
        server.debug_message = MagicMock()
        server._launcher = MagicMock(isolated=False, task_data_path='/tmp')
        eng = engine_mod.TaskEngine(
            server=server,
            id='t1',
            project_id='p1',
            source='s1',
            engine_key='k1',
            address='a.b.s1',
            pipeline={'schema': 2, 'components': []},
            launch_args={'args': ['--foo=bar']},
            prechecked_hosted=prechecked_hosted,
            prechecked_args=prechecked_args,
        )
        eng._check_pipeline = MagicMock()
        eng._task_file_bytes = MagicMock(return_value=b'{}')
        eng._runs_own_source = MagicMock(return_value=False)
        eng._shares_host = MagicMock(return_value=shares_host)
        eng._terminated = AsyncMock()
        eng._send_status_update = AsyncMock(side_effect=_StopAfterChecks())
        return eng

    # 1. Prechecked OSS start skips both duplicate checks on the first start
    eng1 = _make_engine(prechecked_hosted=True, prechecked_args=True, shares_host=False)
    with pytest.raises(_StopAfterChecks):
        await eng1.start_task()
    assert len(hosted_calls) == 0
    assert len(args_macro_calls) == 0

    # 2. A second start on the same engine re-runs both checks (flags were consumed)
    eng1._status.state = engine_mod.TASK_STATE.NONE.value
    with pytest.raises(_StopAfterChecks):
        await eng1.start_task()
    assert len(hosted_calls) == 1
    assert len(args_macro_calls) == 1

    # 3. Prechecked non-SaaS start that escalates to shared-host still enforces hosted_pipeline_args_refusal
    eng2 = _make_engine(prechecked_hosted=True, prechecked_args=True, shares_host=True)
    with pytest.raises(ValueError, match='hosted-args-refused'):
        await eng2.start_task()
    assert len(hosted_args_calls) == 1


# =============================================================================
# THE ENGINE'S OWN REFUSAL, in a real engine process
#
# The checks above are the server's: it refuses such a pipeline before launch.
# The engine refuses it too, because a task can reach an engine without
# passing that check - a .task file on disk, an older host, a pipeline written
# by hand - and only on a HOSTED engine, where the environment is not the
# caller's own. That condition is the whole boundary, and it is read from the
# process's command line, so it is driven here by running the engine twice:
# once with --hosted and once without.
#
# These run only under the engine itself (engine.exe -m pytest), where
# sys.executable IS the engine. Bounded by a timeout, no network, no server.
# =============================================================================


#: The variable the task's macro names.
_VARIABLE = 'RR_TEST_ENV_MACRO'

#: What the engine says when it refuses, from executeTask.
_REFUSED = 'does not read its environment for a task'

#: The marker in the value the HOSTED case uses. It must never appear in a
#: refused run's output: the refusal names where the macro was found and
#: never what the variable held.
_MARKER = 'rr-env-macro-marker-7f3a1c'

#: The value the SELF-HOSTED case gives the variable: a task kind the engine
#: always has, compiled into it rather than loaded from a node module
#: (engine::task::init registers it).
#:
#: This is what makes the expansion OBSERVABLE, and it took a failed run to
#: find an observable that exists. The first version put the macro in the
#: task's `paths.data`, pointing at a drive that cannot be made, and expected
#: the engine to name the path it could not create. It does not: a task file's
#: `paths` block does not become the engine's paths in that shape, and even
#: given the unmakeable path literally the engine runs to completion without
#: naming it. So the assertion could never have passed, and the run that
#: failed did so for a third reason - the task named no `type` at all, so the
#: engine could not construct it (ITask::buildType reads `type`, with an
#: optional `subtype`).
#:
#: Naming the TYPE from the macro cannot fail that way. The engine must USE
#: the expanded text to find the task: expanded, it runs that task; unexpanded,
#: the factory lookup fails naming the macro itself.
_EXPANDED_TASK_KIND = 'sysinfo'


def _unmakeable_data_path():
    """A data path holding the marker, for the case that must be REFUSED.

    Its only job is to carry the marker somewhere the refusal could have
    leaked it from, so the hosted case can assert it did not. The path is
    never created: the task is refused before anything uses it.
    """
    return f'Z:\\{_MARKER}\\data' if os.name == 'nt' else f'/{_MARKER}/data'


def _macro_task(path):
    """A task whose `paths.data` comes from the macro, for the REFUSED case.

    A hosted engine refuses this before it constructs anything, so the task
    needs no `type`: the refusal is the whole behaviour, and it names
    `paths.data` as the place it found the macro.
    """
    import json

    path.write_text(json.dumps({'paths': {'data': f'$ENV[{_VARIABLE}]'}}), encoding='utf-8')
    return path


def _macro_type_task(path):
    """A task whose own TYPE comes from the macro, for the EXPANDED case.

    The engine has to use the expanded text to find the task at all, so the
    expansion is observable in what runs. See ``_EXPANDED_TASK_KIND`` for why
    the observable has to be this and not a path the engine cannot make.
    """
    import json

    path.write_text(json.dumps({'type': f'$ENV[{_VARIABLE}]'}), encoding='utf-8')
    return path


def _engine_run(args, value=None, timeout=120):
    """The engine run with ``args`` and the variable set to ``value``; its whole output.

    ``value`` defaults to the marker-bearing path, which is what the refused
    case wants. The expanded case passes a task kind instead.
    """
    import subprocess
    import sys

    done = subprocess.run(
        [sys.executable, *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
        env={**os.environ, _VARIABLE: _unmakeable_data_path() if value is None else value},
    )
    return (done.stdout or '') + (done.stderr or '')


def test_a_hosted_engine_refuses_a_task_holding_the_macro(tmp_path):
    pytest.importorskip('engLib', reason='Run with engine -m pytest: this drives the real engine')
    task = _macro_task(tmp_path / 'hosted.json')

    output = _engine_run(['--hosted', str(task)])

    # Refused, naming WHERE it was found and never what it held
    assert _REFUSED in output
    assert 'paths.data' in output
    # And it never reached the expansion, so the value cannot appear
    assert _MARKER not in output


def test_a_self_hosted_engine_expands_it_as_it_always_has(tmp_path):
    pytest.importorskip('engLib', reason='Run with engine -m pytest: this drives the real engine')
    task = _macro_type_task(tmp_path / 'self-hosted.json')

    output = _engine_run([str(task)], value=_EXPANDED_TASK_KIND)

    # Not refused...
    assert _REFUSED not in output

    # ...and the macro was EXPANDED, which this can say because the engine had
    # to USE the expanded text: it found and ran that task. Asserting only the
    # refusal's absence would pass even if the engine had stopped before
    # reaching the check at all - which is exactly how the first version of
    # this case failed, so the positive half is the one that matters
    assert f'"{_EXPANDED_TASK_KIND}"' in output

    # And the macro did not survive into the lookup. Unexpanded, the engine
    # fails to construct the task and names the macro itself, which is a
    # different failure from any other and worth excluding by name
    assert 'Could not find a factory' not in output
    assert '$ENV[' not in output
