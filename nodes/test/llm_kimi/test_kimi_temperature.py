# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Each Kimi model gets the temperature its provider accepts.

Moonshot fixes the temperature of the K3 models and of the K2 reasoning models
(https://platform.kimi.ai/docs/api/models-overview.md: "Fixed at 1.0 ... passing
any other value returns an error, so do not pass it explicitly"), so a request
for one carries none. The Moonshot v1 models accept the full range and keep 0.
The model's branch in the node's services.json says which is which
(``fixedTemperature``); the settings each case resolves are the engine's, from
that file.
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

from llm_kimi import IGlobal as node_global  # noqa: E402
from llm_kimi import kimi as node_chat  # noqa: E402

_LOGICAL_TYPE = 'rocketride.llm_kimi'
_TYPE = 'moonshot'
_FIELDS = {'apikey': 'sk-test-connection-key', 'region': 'global'}  # gitleaks:allow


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
    node.glb = types.SimpleNamespace(logicalType=_LOGICAL_TYPE, connConfig={'model': 'kimi-k3.1-pro'})
    node.IEndpoint = types.SimpleNamespace(endpoint=types.SimpleNamespace(bag={}))
    node.beginGlobal()
    return node._chat


def _request(chat, model):
    """What the chat binds onto a request for ``model``, from the engine's settings for it."""
    settings = resolveConfig(rocketlib.getServiceSchema(_LOGICAL_TYPE), {'model': model})
    with chat.calling(chat.resolve_call(settings)):
        return chat.call_kwargs()


def test_the_default_model_is_sent_no_temperature(monkeypatch):
    """The node's default, kimi-k3.1-pro, fixes its temperature: the request leaves it out."""
    schema = rocketlib.getServiceSchema(_LOGICAL_TYPE)
    default = next(p for p in schema['properties'] if isinstance(p, dict) and p.get('name') == 'model')['default']
    assert default == 'kimi-k3.1-pro'

    kwargs = _request(_chat(monkeypatch), default)

    assert kwargs['model'] == 'kimi-k3.1-pro'
    assert 'temperature' not in kwargs


@pytest.mark.parametrize('model', ['kimi-k3', 'kimi-k3.1-pro-highspeed', 'kimi-k2.6', 'kimi-k2-thinking'])
def test_every_model_with_a_fixed_temperature_is_sent_none(monkeypatch, model):
    """The other K3 models and the K2 reasoning models are sent no temperature either."""
    assert 'temperature' not in _request(_chat(monkeypatch), model)


@pytest.mark.parametrize('model', ['kimi-k2-thinking', 'kimi-k2-0905-preview', 'kimi-k3'])
def test_a_custom_k2_or_k3_model_is_sent_no_temperature(monkeypatch, model):
    """A K2 or K3 id typed as a custom model fixes its temperature as its catalog branch does."""
    chat = _chat(monkeypatch)
    settings = resolveConfig(
        rocketlib.getServiceSchema(_LOGICAL_TYPE), {'model': 'custom', 'custom': {'customModel': model}}
    )
    with chat.calling(chat.resolve_call(settings)):
        kwargs = chat.call_kwargs()

    assert kwargs['model'] == model
    assert 'temperature' not in kwargs


def test_a_custom_moonshot_v1_model_keeps_temperature_zero(monkeypatch):
    """A custom id outside the K2 and K3 families takes any temperature, and keeps 0."""
    chat = _chat(monkeypatch)
    settings = resolveConfig(
        rocketlib.getServiceSchema(_LOGICAL_TYPE), {'model': 'custom', 'custom': {'customModel': 'moonshot-v1-auto'}}
    )
    with chat.calling(chat.resolve_call(settings)):
        kwargs = chat.call_kwargs()

    assert kwargs['model'] == 'moonshot-v1-auto'
    assert kwargs['temperature'] == 0


def test_a_moonshot_v1_model_keeps_temperature_zero(monkeypatch):
    """A Moonshot v1 model takes any temperature, and keeps 0 for repeatable pipeline output."""
    kwargs = _request(_chat(monkeypatch), 'moonshot-v1-32k')

    assert kwargs['temperature'] == 0
