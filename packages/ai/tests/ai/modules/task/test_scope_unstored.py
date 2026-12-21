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
from rocketlib.config import resolveConfig
from rocketlib.credentials import CredentialRefused
from rocketlib.testing.credentials import StandInServer

from ai.common.chat import ChatBase
from ai.modules.task.task_credentials import (
    CredentialDecl,
    NodeScopes,
    ScopeField,
    node_scopes,
    not_allowed,
    unchosen,
)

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


# ---- A declared default is not judged at start; the value used is judged at use ----

#: A chat node's model leaf as its services.json declares it: a choice with a default, and a parameter of each call
DEEPSEEK_SCHEMA = {
    'properties': [
        {
            'name': 'model',
            'path': 'model',
            'type': 'string',
            'enum': ['deepseek-v4-flash', 'deepseek-v4-pro'],
            'default': 'deepseek-v4-flash',
        }
    ],
    'params': [{'field': 'model'}],
}
DEEPSEEK = CredentialDecl('deepseek', (ScopeField('model', 'choice'),))


def _deepseek(allowed):
    return StandInServer(
        {'deepseek': {'apikey': 'sk-test'}},
        scopes={'deepseek': {'model': allowed}},
        names={'deepseek': 'Team DeepSeek'},
    ).credentials('deepseek')


def _chat(connection):
    """A chat as a node's IGlobal leaves it: its connection handed over, its model a parameter of each call."""
    chat = ChatBase.__new__(ChatBase)
    chat.connection = connection
    return chat


def test_a_node_storing_no_model_is_not_judged_by_its_declared_default_at_start():
    """The DeepSeek case: the connection allows deepseek-v4-pro, the node's default is deepseek-v4-flash."""
    scopes = node_scopes(DEEPSEEK, {}, 'llm_1', DEEPSEEK_SCHEMA)

    assert not_allowed({'model': ['deepseek-v4-pro']}, scopes) == []
    # The default needs no choice from the person: validation does not warn
    assert unchosen({'model': ['deepseek-v4-flash', 'deepseek-v4-pro']}, scopes) == []


def test_a_connection_allowing_no_model_still_refuses_a_node_storing_none_at_start():
    scopes = node_scopes(DEEPSEEK, {}, 'llm_1', DEEPSEEK_SCHEMA)

    assert not_allowed({'model': []}, scopes) == [{'field': 'model', 'value': None}]


def test_an_empty_declared_default_is_no_choice_and_validation_still_asks_for_one():
    """A text setting declaring ``default: ''`` gives the node nothing to use: a connection allowing several warns."""
    schema = {'properties': [{'name': 'collection', 'path': 'collection', 'type': 'string', 'default': ''}]}
    decl = CredentialDecl('qdrant', (ScopeField('collection', 'text'),))

    scopes = node_scopes(decl, {}, 'store_1', schema)

    assert unchosen({'collection': ['docs', 'payroll']}, scopes) == ['collection']


def test_a_stored_model_is_still_judged_at_start():
    scopes = node_scopes(DEEPSEEK, {'model': 'deepseek-v4-flash'}, 'llm_1', DEEPSEEK_SCHEMA)

    assert not_allowed({'model': ['deepseek-v4-pro']}, scopes) == [{'field': 'model', 'value': 'deepseek-v4-flash'}]


def test_a_call_naming_the_allowed_model_is_served_and_the_declared_default_is_refused_at_use():
    """The node's settings carry the declared default where nothing is stored; the chat checks what each call uses."""
    config = resolveConfig(DEEPSEEK_SCHEMA, {}, provider='llm_deepseek')
    chat = _chat(_deepseek(['deepseek-v4-pro']))

    with chat.calling(chat.resolve_call(config.overlay({'model': 'deepseek-v4-pro'}))):
        assert chat.call.model == 'deepseek-v4-pro'

    for params in ({'model': 'deepseek-v4-flash'}, None):
        with pytest.raises(CredentialRefused, match='^Team DeepSeek \\(yours\\) does not allow deepseek-v4-flash$'):
            with chat.calling(chat.resolve_call(config.overlay(params))):
                pytest.fail('a model the connection does not allow must not be served')
