# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Failure classification and retryability for llm_openai_api (and llm_nebius)."""

import ssl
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

from llm_openai_api import IGlobal as node_global  # noqa: E402
from llm_openai_api import openai_client as node_chat  # noqa: E402

_KEY = 'sk-test-connection-key'  # gitleaks:allow
_REQ = httpx.Request('POST', 'https://llm.example/v1/chat/completions')


class _ChatOpenAI:
    def __init__(self, **kwargs):
        self.kwargs = kwargs


def _chat(monkeypatch, logical_type='rocketride.llm_openai_api'):
    monkeypatch.setitem(sys.modules, 'depends', types.SimpleNamespace(depends=lambda requirements: None))
    monkeypatch.setattr(node_chat, 'ChatOpenAI', _ChatOpenAI)
    creds = (
        {'nebius': {'apikey': _KEY}}
        if logical_type == 'rocketride.llm_nebius'
        else {'openai_compatible': {'apikey': _KEY, 'url': 'https://llm.example/v1'}}
    )
    monkeypatch.setattr(node_global.IGlobal, 'server', StandInServer(creds))
    node = node_global.IGlobal()
    model = 'meta-llama/Llama-3.3-70B-Instruct' if logical_type == 'rocketride.llm_nebius' else 'gpt-qa'
    node.glb = types.SimpleNamespace(logicalType=logical_type, connConfig={'model': model})
    node.IEndpoint = types.SimpleNamespace(endpoint=types.SimpleNamespace(bag={}))
    node.beginGlobal()
    try:
        return node._chat
    finally:
        node.endGlobal()


def _status_error(status: int, message: str):
    response = httpx.Response(status, request=_REQ, json={'error': {'message': message}})
    client = openai.OpenAI(api_key='sk-placeholder', base_url='http://127.0.0.1:9/v1')
    return client._make_status_error_from_response(response)


def test_map_exception_distinguishes_provider_failures(monkeypatch):
    chat = _chat(monkeypatch)

    e401 = chat.map_exception(_status_error(401, f'bad key {_KEY}'))
    assert isinstance(e401, ValueError) and 'refused the key' in str(e401) and _KEY not in str(e401)
    assert e401.__cause__ is None and e401.__suppress_context__

    e404 = chat.map_exception(_status_error(404, 'model gpt-qa does not exist'))
    assert 'model does not exist' in str(e404) and 'model gpt-qa does not exist' not in str(e404)

    e429 = chat.map_exception(_status_error(429, 'too many requests'))
    assert 'rate limit' in str(e429) and 'too many requests' not in str(e429)

    e500 = chat.map_exception(_status_error(500, 'upstream crashed'))
    assert 'HTTP 500' in str(e500) and 'upstream crashed' not in str(e500)

    timeout = chat.map_exception(openai.APITimeoutError(request=_REQ))
    assert 'timed out' in str(timeout)

    unreachable = chat.map_exception(openai.APIConnectionError(request=_REQ))
    assert 'unreachable' in str(unreachable)

    tls_err = openai.APIConnectionError(request=_REQ)
    tls_err.__cause__ = ssl.SSLCertVerificationError('self-signed certificate')
    tls = chat.map_exception(tls_err)
    assert 'TLS refused' in str(tls)

    other = RuntimeError('not an openai error')
    assert chat.map_exception(other) is other


def test_nebius_preset_uses_nebius_name(monkeypatch):
    chat = _chat(monkeypatch, 'rocketride.llm_nebius')
    mapped = chat.map_exception(_status_error(404, 'missing'))
    assert str(mapped).startswith('Nebius: the model does not exist at Nebius:')


def test_is_retryable_error_checks_subclasses_before_api_error(monkeypatch):
    chat = _chat(monkeypatch)
    assert chat.is_retryable_error(_status_error(429, 'slow down')) is True
    assert chat.is_retryable_error(openai.APIConnectionError(request=_REQ)) is True
    assert chat.is_retryable_error(openai.APITimeoutError(request=_REQ)) is True
    assert chat.is_retryable_error(_status_error(401, 'bad key')) is False
    assert chat.is_retryable_error(_status_error(404, 'no model')) is False
