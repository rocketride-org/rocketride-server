# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Every request of a model node is checked against the models its connection allows, before anything is sent.

The check is the chat base's (``ChatBase.calling``), so every LLM and vision node has it through ``LLMBase``. It
reads the model the request actually uses: the node's own, one passed as a parameter, or the id typed for the
Custom choice. The connection is the real ``Credential``, served by rocketlib's stand-in server.
"""

from types import SimpleNamespace

import pytest

from rocketlib.credentials import CredentialRefused
from rocketlib.testing.credentials import StandInServer

from ai.common.chat import ChatBase
from ai.common.llm_base import LLMBase
from ai.common.schema import Question


class _Config(dict):
    """The control's resolved configuration, with the keys a call may pass as parameters."""

    def __init__(self, values, param_keys=()):
        super().__init__(values)
        self.param_keys = frozenset(param_keys)


class _Chat(ChatBase):
    """A chat that records each prompt it would send to its provider."""

    def __init__(self, config):
        super().__init__('test', config, {})
        self.sent = []

    def _chat(self, prompt):
        self.sent.append(prompt)
        return 'an answer'

    def getTokens(self, value):
        return len(value)


class _Node(LLMBase):
    """An LLM node's instance with its call's settings and its IGlobal's chat, and no engine."""

    settings = None


def _connection(allowed):
    """The node's ``openai`` connection, allowing ``allowed`` for ``model`` ('*' for every model)."""
    server = StandInServer(
        {'openai': {'apikey': 'k'}}, scopes={'openai': {'model': allowed}}, names={'openai': 'Team key'}
    )
    return server.credentials('openai')


def _node(chat, settings):
    node = _Node.__new__(_Node)
    node.IGlobal = SimpleNamespace(_chat=chat)
    node.settings = settings
    return node


def _question():
    question = Question()
    question.addQuestion('What is 2+2?')
    return question


#: The model leaves of one call, the model named by the caller
_LIMITS = {'modelTotalTokens': 100000, 'modelOutputTokens': 4096}


def test_a_model_the_connection_does_not_allow_is_refused_and_nothing_is_sent():
    chat = _Chat(_Config({'model': 'gpt-allowed', **_LIMITS}, param_keys={'model'}))
    chat.connection = _connection(['gpt-allowed'])

    with pytest.raises(CredentialRefused) as refused:
        _node(chat, {'model': 'gpt-other', **_LIMITS})._question(_question())

    assert refused.value.code == 'not_allowed'
    assert 'gpt-other' in str(refused.value)
    assert chat.sent == [], 'the request reached the provider'


def test_a_model_the_connection_allows_is_sent():
    chat = _Chat(_Config({'model': 'gpt-allowed', **_LIMITS}, param_keys={'model'}))
    chat.connection = _connection(['gpt-allowed'])

    answer = _node(chat, {'model': 'gpt-allowed', **_LIMITS})._question(_question())

    assert answer.getText() == 'an answer'
    assert len(chat.sent) == 1


def test_a_model_given_as_a_parameter_is_checked_on_its_own_request():
    # The node's own model is allowed; the call names another as its parameter
    chat = _Chat(_Config({'model': 'gpt-allowed', **_LIMITS}, param_keys={'model'}))
    chat.connection = _connection(['gpt-allowed'])
    node = _node(chat, {'model': 'gpt-allowed', **_LIMITS})
    node._question(_question())

    node.settings = {'model': 'gpt-other', **_LIMITS}
    with pytest.raises(CredentialRefused):
        node._question(_question())

    assert len(chat.sent) == 1, 'the parameter reached the provider'


def test_a_custom_model_id_is_checked_by_the_id_typed():
    chat = _Chat(_Config({'model': 'gpt-allowed', **_LIMITS}, param_keys={'model', 'customModel'}))
    chat.connection = _connection(['gpt-allowed', 'custom'])
    custom = {'model': 'custom', 'customModel': 'my-own-model', **_LIMITS}

    with pytest.raises(CredentialRefused) as refused:
        _node(chat, custom)._question(_question())

    assert 'my-own-model' in str(refused.value)
    assert chat.sent == []


def test_a_custom_model_id_is_sent_when_the_connection_allows_every_model():
    chat = _Chat(_Config({'model': 'gpt-allowed', **_LIMITS}, param_keys={'model', 'customModel'}))
    chat.connection = _connection('*')

    _node(chat, {'model': 'custom', 'customModel': 'my-own-model', **_LIMITS})._question(_question())

    assert len(chat.sent) == 1


def test_a_node_whose_model_is_config_is_checked_too():
    # No model leaf is a parameter: the chat resolves its one call at construction
    chat = _Chat(_Config({'model': 'gpt-other', **_LIMITS}))
    chat.connection = _connection(['gpt-allowed'])

    with pytest.raises(CredentialRefused):
        _node(chat, {'model': 'gpt-other', **_LIMITS})._question(_question())

    assert chat.sent == []
