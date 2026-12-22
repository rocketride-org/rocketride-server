# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
A failed GMI Cloud call reads as one sentence that says what went wrong and where to fix it.

The chat is built by the node's IGlobal on the test stand-in server, with
LangChain's ``ChatOpenAI`` replaced by a recorder, so nothing is sent; each
error is the one the openai SDK itself makes of the provider's answer.
"""

import sys
import types
from pathlib import Path

import httpx
import openai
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
_CONFIG = {'model': 'deepseek-ai/DeepSeek-V3-0324'}

#: Where a refused key is fixed, as the sentence names it.
_FIX = 'check the connection chosen for this node in Agent Connections'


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
    node.glb = types.SimpleNamespace(logicalType=_LOGICAL_TYPE, connConfig=dict(_CONFIG))
    node.IEndpoint = types.SimpleNamespace(endpoint=types.SimpleNamespace(bag={}))
    node.beginGlobal()
    return node._chat


def _answer(status, message):
    """The status error the openai SDK makes of an answer whose body carries the provider's message."""
    request = httpx.Request('POST', 'https://api.gmi-serving.com/v1/chat/completions')
    response = httpx.Response(status, request=request, json={'error': {'message': message}})
    client = openai.OpenAI(api_key='sk-test-placeholder', base_url='http://127.0.0.1:9/v1')
    return client._make_status_error_from_response(response)


def test_a_refused_key_names_the_connection_and_never_the_providers_words(monkeypatch):
    """A 401 says the key was refused and where to fix it; its body, which may echo the key, is never shown."""
    error = _answer(401, 'Invalid Authentication: sk-abc***xyz')

    mapped = _chat(monkeypatch).map_exception(error)

    assert str(mapped) == f'GMI Cloud: GMI Cloud refused the key: {_FIX}'
    # The raw error is not chained: a traceback of the sentence prints none of the provider's text
    assert mapped.__cause__ is None and mapped.__suppress_context__


def test_another_answer_names_its_status_and_the_providers_words(monkeypatch):
    """An answer other than a 401 names its status and the provider's own words, sanitized."""
    error = _answer(400, 'Invalid request: temperature must be between 0 and 1')

    mapped = _chat(monkeypatch).map_exception(error)

    assert str(mapped) == (
        'GMI Cloud: GMI Cloud answered with an error (HTTP 400): Invalid request: temperature must be between 0 and 1'
    )


def test_a_missing_model_names_the_model_and_the_endpoint_and_quotes_the_provider(monkeypatch):
    """A 404 says the model does not exist, points at the Model and the connection's host, and quotes the provider."""
    error = _answer(404, 'Model deepseek-ai/DeepSeek-V9 not found')

    mapped = _chat(monkeypatch).map_exception(error)

    assert str(mapped) == (
        "GMI Cloud: the model does not exist at GMI Cloud: check the node's Model, and that the endpoint host "
        'of the connection chosen for this node in Agent Connections serves it (Model deepseek-ai/DeepSeek-V9 not found)'
    )
    # The raw error is not chained: a traceback of the sentence prints none of the provider's text
    assert mapped.__cause__ is None and mapped.__suppress_context__
