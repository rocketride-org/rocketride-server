# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Each model GMI Cloud resells gets the request values its vendor accepts.

GMI Cloud serves vendor models under the vendor's own rules (the node's README).
OpenAI's reasoning models refuse a sampling temperature and count their reasoning
against the output cap, and OpenAI asks for at least 25,000 tokens of room
(https://developers.openai.com/api/docs/guides/reasoning). Anthropic's models from
Claude 4.7 on refuse a temperature other than the default
(https://platform.claude.com/docs/en/about-claude/model-deprecations). Gemini counts
its thinking against the output cap (https://aistudio.google.com/docs/thinking). So
those requests carry no temperature, or the model's whole output window; every other
model keeps temperature 0. The model's branch in the node's services.json says which
(``fixedTemperature``, ``modelOutputTokens``); the settings each case resolves are the
engine's, from that file.
"""

import sys
import types
from pathlib import Path

import pytest
import rocketlib
from rocketlib.config import resolveConfig
from rocketlib.testing.credentials import StandInServer

NODES_SRC = Path(__file__).resolve().parents[2] / 'src' / 'nodes'
while str(NODES_SRC) in sys.path:
    sys.path.remove(str(NODES_SRC))
sys.path.insert(0, str(NODES_SRC))

from llm_gmi_cloud import IGlobal as node_global  # noqa: E402
from llm_gmi_cloud import gmi_cloud as node_chat  # noqa: E402

_LOGICAL_TYPE = 'rocketride.llm_gmi_cloud'
_TYPE = 'gmi'
_FIELDS = {'apikey': 'sk-test-connection-key', 'deployment': 'api'}  # gitleaks:allow


class _ChatOpenAI:
    """Stand-in for LangChain's ``ChatOpenAI``: nothing is sent."""

    def __init__(self, **kwargs):
        self.kwargs = kwargs


def _chat(monkeypatch):
    """The chat the node's IGlobal builds on its connection."""
    monkeypatch.setitem(sys.modules, 'depends', types.SimpleNamespace(depends=lambda requirements: None))
    monkeypatch.setattr(node_chat, 'ChatOpenAI', _ChatOpenAI)
    monkeypatch.setattr(
        node_global.IGlobal, 'server', StandInServer({_TYPE: dict(_FIELDS)}, scopes={_TYPE: {'model': '*'}})
    )
    node = node_global.IGlobal()
    node.glb = types.SimpleNamespace(logicalType=_LOGICAL_TYPE, connConfig={'model': 'deepseek-ai/DeepSeek-V3.2'})
    node.IEndpoint = types.SimpleNamespace(endpoint=types.SimpleNamespace(bag={}))
    node.beginGlobal()
    return node._chat


def _request(chat, model):
    """What a request for ``model`` carries: the LangChain object's values with the call's bound over them."""
    settings = resolveConfig(rocketlib.getServiceSchema(_LOGICAL_TYPE), {'model': model})
    with chat.calling(chat.resolve_call(settings)):
        return {**chat._llm.kwargs, **chat.call_kwargs()}


@pytest.mark.parametrize(
    'model', ['openai/gpt-5.5', 'openai/gpt-5.4-mini', 'openai/gpt-5.4', 'anthropic/claude-opus-4.7']
)
def test_a_model_whose_vendor_refuses_a_temperature_is_sent_none(monkeypatch, model):
    """The OpenAI reasoning models and Claude Opus 4.7: the request leaves the temperature out."""
    request = _request(_chat(monkeypatch), model)

    assert request['model'] == model
    assert 'temperature' not in request


@pytest.mark.parametrize(
    'model, room',
    [
        ('deepseek-ai/DeepSeek-V4-Pro', 384000),
        ('openai/gpt-5.5', 128000),
        ('openai/gpt-5.4-mini', 128000),
        ('google/gemini-3.1-pro-preview', 65536),
        ('google/gemini-3-flash-preview', 65536),
    ],
)
def test_a_model_that_always_reasons_has_room_to_answer(monkeypatch, model, room):
    """A model that reasons before it answers gets its whole output window, well above OpenAI's 25,000."""
    assert _request(_chat(monkeypatch), model)['max_tokens'] == room


@pytest.mark.parametrize(
    'model',
    [
        'deepseek-ai/DeepSeek-V4-Pro',
        'google/gemma-4-31b-it',
        'deepseek-ai/DeepSeek-V3.2',
        'anthropic/claude-sonnet-4.6',
    ],
)
def test_the_models_that_take_a_temperature_keep_zero(monkeypatch, model):
    """The node's default (DeepSeek-V4-Pro), Gemma 4, DeepSeek-V3.2 and Claude Sonnet 4.6 are sent temperature 0."""
    assert _request(_chat(monkeypatch), model)['temperature'] == 0
