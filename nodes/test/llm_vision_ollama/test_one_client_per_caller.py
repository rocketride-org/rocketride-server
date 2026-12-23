# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Ollama Vision builds its HTTP client and LangChain llm once per caller, and endGlobal closes the client.

The IGlobal builds the chat in beginGlobal; every attempt of every call goes
through that chat's one ``ChatOpenAI`` (each request binds its call's model)
and its one HTTP client, which reads nothing from the environment and gives
up no later than an attempt does. Stand-ins replace langchain-openai and the
openai SDK, so nothing reaches a server. Nothing from the engine is imported
at module scope.
"""

from __future__ import annotations

import base64
import importlib
import importlib.util
import ssl
import sys
import types
from pathlib import Path
from types import SimpleNamespace

#: The node's driver module, loaded from its file over the stand-ins.
_DRIVER = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'llm_vision_ollama' / 'ollama_vision.py'

#: A 1x1 PNG, as the instance would receive it.
_PNG = base64.b64decode(
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=='
)


class _Recorder:
    """What the stand-in SDKs built, closed and sent."""

    def __init__(self):
        self.http_clients = []
        self.async_clients = []
        self.llms = []
        self.sent = []


def _stand_ins(rec: _Recorder) -> dict:
    """The modules the driver imports, as stand-ins that record their use."""

    class DefaultHttpxClient:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            self.closed = False
            rec.http_clients.append(self)

        def close(self):
            self.closed = True

    class DefaultAsyncHttpxClient:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            self.closed = False
            rec.async_clients.append(self)

        async def aclose(self):
            self.closed = True

    class _Bound:
        def __init__(self, llm, kwargs):
            self.llm, self.kwargs = llm, kwargs

        def invoke(self, messages):
            rec.sent.append((self.llm, self.kwargs['model']))
            return SimpleNamespace(content='seen')

    class ChatOpenAI:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            rec.llms.append(self)

        def bind(self, **kwargs):
            return _Bound(self, kwargs)

    def _module(name, **attributes):
        module = types.ModuleType(name)
        module.__dict__.update(attributes)
        return module

    return {
        'depends': _module('depends', depends=lambda _requirements: None),
        'openai': _module(
            'openai', DefaultHttpxClient=DefaultHttpxClient, DefaultAsyncHttpxClient=DefaultAsyncHttpxClient
        ),
        'langchain_openai': _module('langchain_openai', ChatOpenAI=ChatOpenAI),
        'langchain_core.messages': _module(
            'langchain_core.messages', HumanMessage=lambda content: content, SystemMessage=lambda content: content
        ),
    }


def _load(monkeypatch, rec: _Recorder):
    """Load the driver over the stand-ins and put it where the IGlobal imports it from (restored after)."""
    for name, module in _stand_ins(rec).items():
        monkeypatch.setitem(sys.modules, name, module)
    spec = importlib.util.spec_from_file_location('nodes.llm_vision_ollama.ollama_vision', _DRIVER)
    driver = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(driver)
    monkeypatch.setitem(sys.modules, 'nodes.llm_vision_ollama.ollama_vision', driver)
    return driver


def test_one_client_serves_every_call_and_end_global_closes_it(monkeypatch):
    rec = _Recorder()
    driver = _load(monkeypatch, rec)

    from rocketlib.process import ProcessApi
    from rocketlib.testing.credentials import StandInServer
    from ai.common.schema import Question

    from ..framework.controls import control_config

    base = importlib.import_module('nodes.llm_vision_ollama.IGlobal').IGlobal
    # The node's Ollama connection: its server, and every model allowed
    served = StandInServer({'ollama': {'serverbase': 'http://localhost:11434'}}, scopes={'ollama': {'model': '*'}})

    class _Global(base):
        """The node's IGlobal with the control's config, endpoint, process and server the engine would give it."""

        config = control_config('rocketride.image_vision_ollama')
        IEndpoint = SimpleNamespace(endpoint=SimpleNamespace(bag={}))
        process = ProcessApi()
        server = served

    glb = _Global()
    glb.beginGlobal()
    chat = glb._chat
    # The connection is fetched once, in beginGlobal, and the chat is built on its server
    assert served.fetches == ['ollama']
    assert chat.connection is not None

    # Two calls, each on its own model, through the one chat
    for model in ('llava:7b', 'llama3.2-vision:11b'):
        question = Question()
        question.addContext('data:image/png;base64,' + base64.b64encode(_PNG).decode('ascii'))
        question.addQuestion('Describe this image.')
        with chat.calling(chat.resolve_call(glb.config.overlay({'model': model}))):
            assert chat.chat(question).getText() == 'seen'

    # Built once: one HTTP client and one llm served both calls
    assert len(rec.http_clients) == 1 and len(rec.llms) == 1
    (client,), (llm,) = rec.http_clients, rec.llms
    assert rec.sent == [(llm, 'llava:7b'), (llm, 'llama3.2-vision:11b')]
    assert llm.kwargs['http_client'] is client and llm.kwargs['openai_proxy'] is None
    # The connection's server, with the /v1 the node appends
    assert llm.kwargs['base_url'] == 'http://localhost:11434/v1'

    # It reads nothing from the environment, connects within the SDK's 5 s, and reads no longer than an attempt lasts
    assert client.kwargs['trust_env'] is False
    for timeout in (client.kwargs['timeout'], llm.kwargs['timeout']):
        assert timeout.connect == driver.CONNECT_TIMEOUT == 5
        assert timeout.read <= driver.HARD_TIMEOUT
    assert not client.closed

    # The async client the SDK takes for async calls is built the same way: the chat's own, reading nothing
    # from the environment, checking the server against the system's store, with the same timeouts
    (async_client,) = rec.async_clients
    assert llm.kwargs['http_async_client'] is async_client
    assert async_client.kwargs['trust_env'] is False
    assert isinstance(async_client.kwargs['verify'], ssl.SSLContext)
    assert async_client.kwargs['timeout'] == client.kwargs['timeout']
    assert not async_client.closed

    glb.endGlobal()
    assert client.closed and async_client.closed and glb._chat is None
