# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Ollama Vision's HTTP client, built on the real httpx, openai and langchain-openai.

An Ollama server is the user's own, so the client trusts the system's store
(an SSL context, not certifi alone), reads no proxy from the environment,
keeps no cookie a server sets, connects within the SDK's 5 seconds and reads
no longer than an attempt lasts. A failed llm build closes the client. The
server is an ``httpx.MockTransport``, so nothing leaves the process. Nothing
from the engine is imported at module scope.
"""

from __future__ import annotations

import importlib.util
import ssl
from pathlib import Path

import pytest

#: The node's driver module, loaded from its file over the real libraries.
_DRIVER = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'llm_vision_ollama' / 'ollama_vision.py'

#: The Ollama connection's default server, as the chat addresses it.
_SERVER = 'http://localhost:11434/v1'


@pytest.fixture
def made(monkeypatch):
    """Every httpx client built and every default SSL context made, while the test runs."""
    import httpx

    seen = {'clients': [], 'contexts': []}
    build_client, build_context = httpx.Client.__init__, ssl.create_default_context

    def client(self, *args, **kwargs):
        build_client(self, *args, **kwargs)
        seen['clients'].append((self, kwargs))

    def context(*args, **kwargs):
        made_context = build_context(*args, **kwargs)
        seen['contexts'].append((made_context, args, kwargs))
        return made_context

    monkeypatch.setattr(httpx.Client, '__init__', client)
    monkeypatch.setattr(ssl, 'create_default_context', context)
    return seen


def _driver():
    """The node's driver module over the real libraries; never cached in ``sys.modules``."""
    pytest.importorskip('langchain_openai')
    spec = importlib.util.spec_from_file_location('_vision_ollama_real_http', _DRIVER)
    driver = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(driver)
    return driver


def _chat(driver):
    """The driver's chat over the control's default config and its connection's server, as its IGlobal builds it."""
    from rocketlib.process import ProcessApi

    from ..framework.controls import control_config

    config = control_config('rocketride.image_vision_ollama')
    return driver.Chat('llm_vision_ollama', config, {}, process=ProcessApi(), serverbase=_SERVER)


def test_the_client_trusts_the_system_store_and_reads_nothing_from_the_environment(monkeypatch, made):
    monkeypatch.setenv('HTTPS_PROXY', 'http://proxy.example:3128')
    monkeypatch.setenv('HTTP_PROXY', 'http://proxy.example:3128')
    chat = _chat(_driver())
    try:
        client = chat._http_client
        (built, kwargs), *_ = [entry for entry in made['clients'] if entry[0] is client]

        # The system store: a default context with no CA of the node's own, handed to httpx as verify
        assert isinstance(kwargs['verify'], ssl.SSLContext)
        assert any(
            context is kwargs['verify'] and not args and not ctx_kwargs
            for context, args, ctx_kwargs in made['contexts']
        )
        # No proxy from the environment
        assert kwargs['trust_env'] is False and client._mounts == {}

        # The SDK's 5 s to connect; the attempt's 30 s for the rest, on the client and on the SDK above it
        for timeout in (client.timeout, chat._llm.root_client.timeout):
            assert (timeout.connect, timeout.read) == (5.0, 30)
        assert chat._llm.root_client._client is client
    finally:
        chat.close()
    assert client.is_closed


def test_the_client_keeps_no_cookie_a_server_sets(made):
    import httpx

    chat = _chat(_driver())
    sent = []

    def server(request):
        sent.append(request.headers.get('cookie'))
        return httpx.Response(200, headers={'set-cookie': 'session=abc; Path=/'}, json={})

    try:
        client = chat._http_client
        # The real client, its transport replaced by a server in this process
        client._transport = httpx.MockTransport(server)
        client.get(f'{_SERVER}/models')
        client.get(f'{_SERVER}/models')
        assert sent == [None, None], 'a cookie the server set went back to it'
        assert len(client.cookies.jar) == 0
    finally:
        chat.close()

    # The check can see a kept cookie: a plain httpx client sends it back
    sent.clear()
    with httpx.Client(transport=httpx.MockTransport(server)) as plain:
        plain.get(f'{_SERVER}/models')
        plain.get(f'{_SERVER}/models')
    assert sent == [None, 'session=abc']


def test_a_failed_llm_build_closes_the_client(monkeypatch, made):
    driver = _driver()

    def refuse(**_kwargs):
        raise ValueError('the llm could not be built')

    monkeypatch.setattr(driver, 'ChatOpenAI', refuse)
    with pytest.raises(ValueError, match='could not be built'):
        _chat(driver)

    (client, _kwargs), *_ = made['clients']
    assert client.is_closed


@pytest.mark.parametrize(
    'serverbase', ['http://admin:S3cret-typed@ollama.internal:11434', 'http://admin@ollama.internal:11434/v1']
)
def test_a_server_address_that_carries_a_login_is_refused(made, serverbase):
    """Red on the code that sent the login in the plain LLM URL field to the server as a Basic header."""
    from rocketlib.process import ProcessApi

    from ..framework.controls import control_config

    driver = _driver()
    config = control_config('rocketride.image_vision_ollama')
    with pytest.raises(ValueError) as refused:
        driver.Chat('llm_vision_ollama', config, {}, process=ProcessApi(), serverbase=serverbase)
    said = str(refused.value)
    assert said.startswith("Ollama: the Ollama connection's LLM URL holds a login") and 'OpenAI-Compatible API' in said
    assert 'S3cret-typed' not in said and 'admin' not in said and 'ollama.internal' not in said
    assert made['clients'] == []


@pytest.mark.parametrize('serverbase', [None, '', '   '], ids=['absent', 'empty', 'blank'])
def test_a_connection_with_no_server_address_is_refused_by_name(made, serverbase):
    """No address is never left to ChatOpenAI, which would read OPENAI_API_BASE in its place."""
    from rocketlib.process import ProcessApi

    from ..framework.controls import control_config

    driver = _driver()
    config = control_config('rocketride.image_vision_ollama')
    with pytest.raises(ValueError, match="^Ollama: the Ollama connection's LLM URL is empty$"):
        driver.Chat('llm_vision_ollama', config, {}, process=ProcessApi(), serverbase=serverbase)
    assert made['clients'] == []


def test_the_server_address_is_no_setting_of_the_node():
    """No conversion: a pipe that still stores the address in the node's config is refused, the key named."""
    import rocketlib
    from rocketlib.config import ConfigError, resolveConfig

    with pytest.raises(ConfigError, match='serverbase'):
        resolveConfig(rocketlib.getServiceSchema('rocketride.image_vision_ollama'), {'serverbase': _SERVER})
