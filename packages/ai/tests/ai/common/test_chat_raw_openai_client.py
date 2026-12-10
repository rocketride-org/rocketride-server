# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The raw ``openai`` client of an OpenAI-compatible chat takes the chat model's key, never OPENAI_API_KEY (R424).

It also sends through an HTTP client that reads nothing from the environment
and that the chat closes: the driver's own, or one the chat builds.

``ChatBase.raw_openai_client`` serves the non-egress OpenAI-compatible chat
nodes (glm, gmi_cloud, kimi, minimax, ollama, baidu_qianfan) a client for the
reasoning stream, built from the LangChain object's base URL and key. Given None
the ``openai`` SDK reads OPENAI_API_KEY, and given '' it refuses in its own
words, so a model holding no key (a keyless local server; a client is only
built for a model with a base URL) gets the fixed ``KEYLESS_API_KEY``.
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from types import SimpleNamespace

import pytest

pytest.importorskip('openai')

from ai.common.chat import KEYLESS_API_KEY, ChatBase  # noqa: E402

#: The local server the chat models below point at.
_BASE_URL = 'http://localhost:11434/v1'


@pytest.fixture
def environment(monkeypatch):
    """Every OPENAI_* variable the SDK would read, set."""
    monkeypatch.setenv('OPENAI_API_KEY', 'sk-from-environment')
    monkeypatch.setenv('OPENAI_BASE_URL', 'https://base-url-from-environment.example/v1')


def _chat(llm):
    """A ChatBase whose LangChain object is ``llm``, without a node config."""
    chat = ChatBase.__new__(ChatBase)
    chat._keyed = OrderedDict()
    chat._keyed_lock = threading.Lock()
    chat._llm = llm
    return chat


@pytest.mark.parametrize('key', [None, '', '   '])
def test_a_model_without_a_key_gets_the_keyless_key(environment, key):
    """None or blank: the client gets KEYLESS_API_KEY and the model's own base URL, nothing from the environment."""
    client = _chat(SimpleNamespace(openai_api_base=_BASE_URL, openai_api_key=key)).raw_openai_client()

    assert client.api_key == KEYLESS_API_KEY
    assert str(client.base_url).startswith(_BASE_URL)


def test_the_key_the_model_holds_is_passed_as_is(environment):
    """The happy path: a real ChatOpenAI's key and base URL reach the raw client unchanged."""
    # LangChain is optional here: without it this test skips and the SDK-only tests still run
    langchain_openai = pytest.importorskip('langchain_openai')

    llm = langchain_openai.ChatOpenAI(model='m', base_url=_BASE_URL, api_key='node-key')
    client = _chat(llm).raw_openai_client()

    assert client.api_key == 'node-key'
    assert str(client.base_url).startswith(_BASE_URL)


def test_a_model_without_a_base_url_gets_no_raw_client(environment):
    """No base URL, no raw client: the key rule never applies to an endpoint the model did not name."""
    assert _chat(SimpleNamespace(openai_api_base=None, openai_api_key=None)).raw_openai_client() is None


def test_the_raw_client_sends_through_the_drivers_own_http_client(environment):
    """A driver that keeps an ``_http_client``: the raw client sends through it, so the driver's close() covers it."""
    import httpx

    chat = _chat(SimpleNamespace(openai_api_base=_BASE_URL, openai_api_key='k'))
    chat._http_client = httpx.Client(trust_env=False)
    try:
        client = chat.raw_openai_client()

        assert client._client is chat._http_client
        assert chat._raw_http_client is None
    finally:
        chat._http_client.close()


def test_a_driver_without_an_http_client_gets_one_without_the_environment_closed_by_close(environment, monkeypatch):
    """No ``_http_client``: the chat builds one that reads no proxy, reuses it, and closes it in close()."""
    monkeypatch.setenv('HTTPS_PROXY', 'http://proxy-from-environment.example:3128')
    chat = _chat(SimpleNamespace(openai_api_base=_BASE_URL, openai_api_key='k'))

    first = chat.raw_openai_client()
    chat._keyed.clear()
    second = chat.raw_openai_client()

    assert first._client is chat._raw_http_client
    assert second._client is chat._raw_http_client
    assert chat._raw_http_client.trust_env is False

    built = chat._raw_http_client
    chat.close()

    assert built.is_closed
    assert chat._raw_http_client is None
