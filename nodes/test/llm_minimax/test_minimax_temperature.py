# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Each MiniMax model gets the temperature its provider accepts.

MiniMax fixes the temperature of its current models (MiniMax-M4, MiniMax-M4-Highspeed,
MiniMax-M3.1-Flash, MiniMax-M3, and DeepSeek-Flash while it thinks: "Not supported
(fixed 1)", https://platform.minimax.io/docs/guides/text-models-matrix.md), so a
request for one carries none, on the LangChain object or bound per call. A retired
M2 model keeps the temperature 0 it was sent before. The model's branch in the node's
services.json says which is which (``fixedTemperature``); the settings each case
resolves are the engine's, from that file.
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

from llm_minimax import IGlobal as node_global  # noqa: E402
from llm_minimax import minimax as node_chat  # noqa: E402

_LOGICAL_TYPE = 'rocketride.llm_minimax'
_TYPE = 'minimax'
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
    node.glb = types.SimpleNamespace(logicalType=_LOGICAL_TYPE, connConfig={'model': 'MiniMax-M4'})
    node.IEndpoint = types.SimpleNamespace(endpoint=types.SimpleNamespace(bag={}))
    node.beginGlobal()
    return node._chat


def _request(chat, model):
    """What a request for ``model`` carries: the LangChain object's values with the call's bound over them."""
    settings = resolveConfig(rocketlib.getServiceSchema(_LOGICAL_TYPE), {'model': model})
    with chat.calling(chat.resolve_call(settings)):
        return {**chat._llm.kwargs, **chat.call_kwargs()}


@pytest.mark.parametrize(
    'model', ['MiniMax-M4', 'MiniMax-M4-Highspeed', 'MiniMax-M3.1-Flash', 'MiniMax-M3', 'DeepSeek-Flash']
)
def test_a_model_with_a_fixed_temperature_is_sent_none(monkeypatch, model):
    """The default (MiniMax-M4) and every other current model: the request leaves the temperature out."""
    request = _request(_chat(monkeypatch), model)

    assert request['model'] == model
    assert 'temperature' not in request


def test_a_retired_m2_model_keeps_temperature_zero(monkeypatch):
    """A pipeline still on MiniMax-M2 is sent the temperature it was sent before."""
    assert _request(_chat(monkeypatch), 'MiniMax-M2')['temperature'] == 0
