# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The xAI request asks for no more output than xAI documents.

xAI states no maximum output for its current models: each model page gives the
context window alone (https://docs.grok.com/developers/models/grok-4.3, 1,000,000
tokens). Its API reference says of ``max_completion_tokens`` that it "only applies to
visible output tokens (i.e. does not apply to tokens used for reasoning ...)" and
"Defaults to 128,000 when unset"
(https://docs.grok.com/developers/rest-api-reference/inference/chat-completions.md).
So each current model's branch in the node's services.json pins 128,000, the one
figure xAI documents: reasoning has its own room, and the prompt keeps the rest of
the window. The settings each case resolves are the engine's, from that file, and
the request values are what the node binds onto LangChain's ``ChatXAI``, which a
recorder stands in for (nothing is sent).
"""

import importlib
import importlib.util
import sys
import types
import uuid
from pathlib import Path

import pytest
import rocketlib
from rocketlib.config import resolveConfig
from rocketlib.testing.credentials import StandInServer

NODE_DIR = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'llm_xai'
_LOGICAL_TYPE = 'rocketride.llm_xai'
_TYPE = 'xai'
_KEY = 'xai-test-connection-key'  # gitleaks:allow


class _ChatXAI:
    """Stand-in for LangChain's ``ChatXAI``: records what it was built with, sends nothing."""

    def __init__(self, **kwargs):
        self.kwargs = kwargs


def _chat(monkeypatch):
    """The chat the node's IGlobal builds on its connection, over the stand-in ``ChatXAI``."""
    monkeypatch.setitem(sys.modules, 'depends', types.SimpleNamespace(depends=lambda requirements: None))
    monkeypatch.setitem(sys.modules, 'langchain_xai', types.SimpleNamespace(ChatXAI=_ChatXAI))
    package = f'_xai_output_cap_{uuid.uuid4().hex[:8]}'
    spec = importlib.util.spec_from_file_location(
        package, NODE_DIR / '__init__.py', submodule_search_locations=[str(NODE_DIR)]
    )
    monkeypatch.setitem(sys.modules, package, importlib.util.module_from_spec(spec))
    spec.loader.exec_module(sys.modules[package])
    cls = importlib.import_module(f'{package}.IGlobal').IGlobal
    monkeypatch.setattr(cls, 'server', StandInServer({_TYPE: {'apikey': _KEY}}, scopes={_TYPE: {'model': '*'}}))
    node = cls()
    node.glb = types.SimpleNamespace(logicalType=_LOGICAL_TYPE, connConfig={})
    node.IEndpoint = types.SimpleNamespace(endpoint=types.SimpleNamespace(bag={}))
    node.beginGlobal()
    return node


def _request(node, model):
    """What a request for ``model`` (None: the node's default) binds onto the LangChain object."""
    chat = node._chat
    settings = resolveConfig(rocketlib.getServiceSchema(_LOGICAL_TYPE), {'model': model} if model else {})
    with chat.calling(chat.resolve_call(settings)):
        return chat.call_kwargs()


def test_the_default_model_asks_for_no_more_than_xai_documents(monkeypatch):
    """Grok 4.3 (the default) is sent 128,000, not 900,000."""
    node = _chat(monkeypatch)
    try:
        request = _request(node, None)
    finally:
        node.endGlobal()

    assert request['model'] == 'grok-4.3'
    assert request['max_tokens'] == 128000


@pytest.mark.parametrize('model', ['grok-4.6', 'grok-4.5', 'grok-4.20-multi-agent'])
def test_every_current_model_asks_for_no_more_than_xai_documents(monkeypatch, model):
    """The other current models: 128,000, never their whole window."""
    node = _chat(monkeypatch)
    try:
        assert _request(node, model)['max_tokens'] == 128000
    finally:
        node.endGlobal()
