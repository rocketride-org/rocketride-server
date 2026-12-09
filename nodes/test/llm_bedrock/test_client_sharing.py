# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Every Bedrock model object shares the chat's two boto3 clients, built once and closed at the end.

The driver keeps one LangChain object per model and output window, and those objects
share the boto3 clients the chat built from the node's keys and region when it started,
so a model switch does not open new connections. These tests build objects through the
real driver and the real langchain-aws classes; no request is sent and no key is used.
"""

from __future__ import annotations

import importlib.util
import os

import pytest

pytest.importorskip('langchain_aws')

import rocketlib  # noqa: E402
from rocketlib.config import resolveConfig  # noqa: E402

_MOD_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), '..', '..', 'src', 'nodes', 'llm_bedrock', 'bedrock.py'
)


def _module():
    """Load the node's driver module from its source."""
    spec = importlib.util.spec_from_file_location('_llm_bedrock_client_sharing_test', _MOD_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _config():
    """The node's resolved config: a custom model, example keys and a region."""
    config = {
        'model': 'custom',
        'custom': {
            'customModel': 'anthropic.claude-3-haiku-20240307-v1:0',
            'modelTotalTokens': 200000,
            'modelOutputTokens': 8192,
        },
        'accessKey': 'AKIDEXAMPLE',
        'secretKey': 'secret-example',
        'region': 'us-east-1',
    }
    schema = rocketlib.getServiceSchema('llm_bedrock')
    assert schema is not None, 'llm_bedrock is not registered with the engine'
    return resolveConfig(schema, config)


def _chat():
    """Build the node's driver from a resolved config, as the node does."""
    return _module().Chat('llm_bedrock', _config(), {})


def test_the_clients_are_built_once_and_closed_at_the_end(monkeypatch):
    """The chat's two clients serve every object, and endGlobal closes both and lets the chat go."""
    from nodes.llm_bedrock.IGlobal import IGlobal

    chat = _chat()
    first = chat._build('us.anthropic.claude-3-haiku-20240307-v1:0', 1024)
    assert (first.client, first.bedrock_client) == (chat._client, chat._bedrock_client)

    closed = []
    for client in (chat._client, chat._bedrock_client):
        monkeypatch.setattr(client, 'close', lambda client=client: closed.append(client))
    glb = IGlobal.__new__(IGlobal)
    glb._chat = chat
    glb.endGlobal()

    assert closed == [chat._client, chat._bedrock_client]
    assert glb._chat is None
