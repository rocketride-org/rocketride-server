# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
A hosted engine refuses a pipeline holding the engine's ``$ENV[...]`` macro (R468 (b)).

The engine expands every string of a task's JSON with its macro table
(engLib/task/core/execute.cpp executeTask: value.expandTree), and a string that
starts with ``$ENV[NAME]`` becomes the task process's value of NAME
(engine-core apLib/util/Vars.hpp expandEnvInplace). On a hosted engine that is
whatever the platform left in a task's environment, so the server refuses such
a pipeline at every start and at validate, naming the component and the field,
never the value. The check is wider than the engine's trigger so it is never
narrower: any case, anywhere in a key or a value, at any depth, with each of
the engine's ``%name%`` macros able to stand for any text (it is substituted
first: an empty one, or ``%trace%`` holding the --trace value a pipeline
chose, could complete ``$ENV[``). A self-hosted engine is unchanged.
"""

from __future__ import annotations

import os

import pytest

from ai.modules.task.pipeline import ENGINE_ENV_MACRO_REFUSED, _holds_engine_env_macro, engine_env_macro_errors

#: A value the engine would expand into the platform's key.
_MACRO = '$ENV[ROCKETRIDE_OPENAI_KEY]'


def _pipeline(config):
    """One component holding ``config``."""
    return {'schema': 2, 'components': [{'id': 'llm_1', 'provider': 'llm_openai', 'config': config}]}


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


def test_a_long_run_of_macros_is_read_in_linear_time():
    """A tenant's text is read at validate and at every start: 20,000 macros, with and without the macro after them,
    are read at once (as written, the spellings backtracked cubically: 2,000 macros took 20 s).
    """
    import time

    start = time.perf_counter()
    assert _holds_engine_env_macro('%%' * 20000) is False
    assert _holds_engine_env_macro('%%' * 20000 + '[x]') is True
    assert time.perf_counter() - start < 1.0


@pytest.mark.parametrize('saas', [True, False])
def test_a_hosted_engine_refuses_the_macro_at_start_and_a_self_hosted_one_does_not(monkeypatch, saas):
    import rocketlib

    import ai.modules.task.task_engine as engine

    monkeypatch.setattr(engine, '_is_saas_engine', lambda: saas)
    monkeypatch.setattr(rocketlib, 'getServiceDefinition', lambda provider: {'path': f'nodes.{provider}'})
    monkeypatch.setattr(engine, 'saas_pipeline_violation', lambda *args, **kwargs: None)

    refusal = engine.hosted_refusal(_pipeline({'apikey': _MACRO}), environ={})

    if saas:
        assert refusal == ENGINE_ENV_MACRO_REFUSED.format(where='llm_1: config.apikey')
    else:
        assert refusal is None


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

#: The marker in the variable's value. Its appearance in the engine's output
#: is what proves the macro EXPANDED: the engine cannot print it without
#: having read the variable.
_MARKER = 'rr-env-macro-marker-7f3a1c'


def _unmakeable_data_path():
    """A data path the engine cannot make, holding the marker.

    The engine makes a task's directories after the expansion and reports a
    path it cannot make BY NAME, which is the observable the self-hosted run
    needs. A drive that does not exist on Windows, and a directory directly
    under the root elsewhere, both fail for an ordinary user.
    """
    return f'Z:\\{_MARKER}\\data' if os.name == 'nt' else f'/{_MARKER}/data'


def _macro_task(path):
    """A task whose DATA PATH comes from the macro, written to ``path``.

    The task's own shape does not matter; what matters is reaching a point
    where the EXPANDED value is observable. The job config is logged BEFORE
    the expansion, so it shows the macro's text and proves nothing;
    ``paths.data`` is read after it.
    """
    import json

    path.write_text(json.dumps({'paths': {'data': f'$ENV[{_VARIABLE}]'}}), encoding='utf-8')
    return path


def _engine_run(args, timeout=120):
    """The engine run with ``args``, the marker in its environment; its whole output."""
    import subprocess
    import sys

    done = subprocess.run(
        [sys.executable, *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
        env={**os.environ, _VARIABLE: _unmakeable_data_path()},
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
    task = _macro_task(tmp_path / 'self-hosted.json')

    output = _engine_run([str(task)])

    # Not refused...
    assert _REFUSED not in output
    # ...and it got PAST the check with the value expanded: the engine names
    # the data path it could not make, which IS the variable's value.
    # Asserting only the refusal's absence would pass even if the engine had
    # stopped before reaching the check at all
    assert _MARKER in output
