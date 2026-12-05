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
narrower: any case, anywhere in a key or a value, at any depth, also after the
engine's ``%name%`` macros are removed (one that expands to nothing could leave
``$ENV[`` at the start). A self-hosted engine is unchanged.
"""

from __future__ import annotations

import pytest

from ai.modules.task.pipeline import ENGINE_ENV_MACRO_REFUSED, engine_env_macro_errors

#: A value the engine would expand into the platform's key.
_MACRO = '$ENV[ROCKETRIDE_OPENAI_KEY]'


def _pipeline(config):
    """One component holding ``config``."""
    return {'components': [{'id': 'llm_1', 'provider': 'llm_openai', 'config': config}]}


@pytest.mark.parametrize(
    'config, path',
    [
        ({'apikey': _MACRO}, 'config.apikey'),
        # The comma-separated list form
        ({'apikey': '$ENV[ROCKETRIDE_OPENAI_KEY,ROCKETRIDE_QDRANT_APIKEY]'}, 'config.apikey'),
        # Inside an array, at depth (a tool_http_request header)
        ({'headers': [{'name': 'Authorization', 'value': _MACRO}]}, 'config.headers[0].value'),
        # Secure parameters ride the component's config
        ({'secureParameters': {'token': _MACRO}}, 'config.secureParameters.token'),
        # Wider than the engine: any case, leading text, an empty %macro% in front of it
        ({'apikey': '$env[ROCKETRIDE_OPENAI_KEY]'}, 'config.apikey'),
        ({'apikey': ' ' + _MACRO}, 'config.apikey'),
        ({'apikey': '%trace%' + _MACRO}, 'config.apikey'),
        ({'apikey': '$EN%x%V[ROCKETRIDE_OPENAI_KEY]'}, 'config.apikey'),
        # A key as well as a value
        ({_MACRO: 'x'}, f'config.{_MACRO}'),
    ],
)
def test_every_form_of_the_macro_is_found_and_named_by_its_place_never_its_value(config, path):
    errors = engine_env_macro_errors(_pipeline(config))

    assert errors and errors[0]['id'] == 'llm_1'
    assert errors[0]['message'] == ENGINE_ENV_MACRO_REFUSED.format(where=f'llm_1: {path}')
    assert 'ROCKETRIDE_OPENAI_KEY]' not in errors[0]['message'].replace(path, '')


def test_the_pipelines_own_fields_are_read_too():
    errors = engine_env_macro_errors({'name': _MACRO, 'components': []})

    assert [error['id'] for error in errors] == ['pipeline']


@pytest.mark.parametrize(
    'config',
    [
        {'apikey': '${ROCKETRIDE_OPENAI_KEY}'},
        {'apikey': 'sk-literal', 'path': '%execPath%/models', 'note': 'costs $5 per run'},
        {'headers': [{'name': 'X', 'value': 'ENV[not a macro]'}]},
    ],
)
def test_a_pipeline_without_the_macro_passes(config):
    assert engine_env_macro_errors(_pipeline(config)) == []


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
