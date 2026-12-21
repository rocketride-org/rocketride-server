# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
A scoped setting a node stores no value for is no refusal at start: the value may arrive with each call.

The assistant's chat node stores no model; the model travels with each call, and the node checks it there
(``Credential.require``). So a start refuses an unstored setting only when the connection allows nothing there at
all. At use, a value the connection does not allow is refused, and no value at all where it allows more than one
is refused with a sentence a person can act on.
"""

import pytest
from rocketlib.credentials import CredentialRefused
from rocketlib.testing.credentials import StandInServer

from ai.modules.task.task_credentials import NodeScopes, not_allowed

UNSTORED = NodeScopes((('model', None),))


@pytest.mark.parametrize(
    'allowed',
    [
        {'model': '*'},
        {'model': ['*']},
        {'model': ['gpt-4o', 'gpt-4o-mini', 'o3']},
        {'model': ['meta-llama/*']},
        {'model': ['gpt-4o']},
    ],
    ids=['every-choice', 'every-text', 'three', 'a-pattern', 'exactly-one'],
)
def test_a_start_with_no_model_stored_is_not_refused_when_the_connection_allows_one_or_more(allowed):
    assert not_allowed(allowed, UNSTORED) == []


@pytest.mark.parametrize('allowed', [{}, {'model': []}], ids=['absent', 'empty'])
def test_a_start_with_no_model_stored_is_refused_when_the_connection_allows_none(allowed):
    assert not_allowed(allowed, UNSTORED) == [{'field': 'model', 'value': None}]


def _connection(allowed):
    return StandInServer(
        {'openai_compatible': {'url': 'https://llm.example'}},
        scopes={'openai_compatible': {'model': allowed}},
        names={'openai_compatible': 'Local LLM'},
    ).credentials('openai_compatible')


def _refusal(connection, value):
    try:
        connection.require('model', value)
    except CredentialRefused as refused:
        return str(refused)
    return None


def test_a_model_sent_with_a_call_on_a_connection_allowing_every_model_is_checked_there_and_served():
    connection = _connection(['*'])

    assert _refusal(connection, 'qwen2.5-coder') is None


def test_a_connection_limited_to_three_models_serves_each_and_refuses_a_fourth_at_use():
    connection = _connection(['gpt-4o', 'gpt-4o-mini', 'o3'])

    assert [_refusal(connection, model) for model in ('gpt-4o', 'gpt-4o-mini', 'o3')] == [None, None, None]
    assert _refusal(connection, 'gpt-4.1') == 'Local LLM (yours) does not allow gpt-4.1'


def test_no_model_at_use_where_several_are_allowed_asks_the_person_to_choose_one():
    assert _refusal(_connection(['gpt-4o', 'o3']), None) == 'Local LLM (yours) allows more than one model: choose one'
    assert _refusal(_connection(['*']), '') == 'Local LLM (yours) allows more than one model: choose one'


def test_exactly_one_model_still_fills_in():
    assert _connection(['gpt-4o']).only('model') == 'gpt-4o'
