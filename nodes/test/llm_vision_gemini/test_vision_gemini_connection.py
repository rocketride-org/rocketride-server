# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The Gemini Vision node fetches its ``google`` connection (API key mode) once, in beginGlobal, and builds its client
from the key.
"""

import base64
import importlib
import importlib.util
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from rocketlib.testing.credentials import CredentialRefused, StandInServer

NODE_DIR = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'llm_vision_gemini'

#: The Gemini API key of the node's Google connection, as the stand-in server serves it
KEY = 'AIza-test-connection-key'  # gitleaks:allow

#: Every client the node built
BUILT: list = []


class _Aio:
    """Stand-in for the client's async side (``Client.aio``), which closes on its own: records its close."""

    def __init__(self):
        self.closed = False

    async def aclose(self):
        self.closed = True


class _Client:
    """Stand-in for google-genai's Client: records its arguments and its close, and that of its async side."""

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.closed = False
        self.aio = _Aio()
        self.models = SimpleNamespace(generate_content=lambda **_: SimpleNamespace(text='seen'))
        BUILT.append(self)

    def close(self):
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def _iglobal(monkeypatch, server):
    """The node's IGlobal, loaded as a package of its own, with ``server`` as its server."""
    monkeypatch.setitem(sys.modules, 'depends', SimpleNamespace(depends=lambda *_: None))
    package = f'_llm_vision_gemini_{uuid.uuid4().hex[:8]}'
    spec = importlib.util.spec_from_file_location(
        package, NODE_DIR / '__init__.py', submodule_search_locations=[str(NODE_DIR)]
    )
    monkeypatch.setitem(sys.modules, package, importlib.util.module_from_spec(spec))
    spec.loader.exec_module(sys.modules[package])
    monkeypatch.setattr(importlib.import_module(f'{package}.gemini_vision'), 'genai', SimpleNamespace(Client=_Client))
    cls = importlib.import_module(f'{package}.IGlobal').IGlobal
    cls.server = server
    glb = cls()
    glb.glb = SimpleNamespace(
        controlId='c1', id='llm_1', name='llm_1', logicalType='rocketride.image_vision_gemini', physicalType='python',
        capabilities=0, connConfig={},
    )  # fmt: skip
    glb.IEndpoint = SimpleNamespace(endpoint=SimpleNamespace(bag={}))
    BUILT.clear()
    return glb


def test_the_key_is_fetched_once_and_the_client_closed_at_the_end(monkeypatch):
    server = StandInServer({'google': {'credentialMode': 'apiKey', 'apikey': KEY}}, scopes={'google': {'model': '*'}})
    glb = _iglobal(monkeypatch, server)

    glb.beginGlobal()
    assert server.fetches == ['google'], 'one fetch, in beginGlobal'
    assert [client.kwargs['api_key'] for client in BUILT] == [KEY]

    glb.endGlobal()
    assert BUILT[0].closed, 'endGlobal closed the client'
    assert BUILT[0].aio.closed, 'and its async side, which the client does not close with itself'


def test_each_call_closes_its_own_client_and_the_async_side_of_it(monkeypatch):
    """A call sends on a client of its own, and closes both of its HTTP clients when its request ends."""
    from rocketlib.process import ProcessApi
    from ai.common.schema import Question

    server = StandInServer({'google': {'credentialMode': 'apiKey', 'apikey': KEY}}, scopes={'google': {'model': '*'}})
    glb = _iglobal(monkeypatch, server)
    monkeypatch.setattr(type(glb), 'process', ProcessApi(), raising=False)
    glb.beginGlobal()
    chat = glb._chat

    question = Question()
    question.addContext('data:image/png;base64,' + base64.b64encode(b'image').decode('ascii'))
    question.addQuestion('Describe this image.')
    with chat.calling(chat.resolve_call(glb.config.overlay({'model': 'models/gemini-2.5-flash'}))):
        assert chat.chat(question).getText() == 'seen'

    control, call = BUILT
    assert call.closed and call.aio.closed, "the call's client and its async side are closed when the request ends"
    assert not control.closed and not control.aio.closed

    glb.endGlobal()
    assert control.closed and control.aio.closed


def test_a_timed_out_request_has_ended_before_the_retry_starts(monkeypatch):
    """The first request hangs past the wait and ends only on its own limit, as httpx does; the retry waits for it."""
    import threading
    import time

    from rocketlib.process import ProcessApi
    from ai.common.schema import Question

    glb = _iglobal(monkeypatch, StandInServer({'gemini': {'apikey': KEY}}, scopes={'gemini': {'model': '*'}}))
    monkeypatch.setattr(type(glb), 'process', ProcessApi(), raising=False)
    glb.beginGlobal()
    chat = glb._chat
    module = sys.modules[type(chat).__module__]
    in_flight = threading.Event()
    overlapped = []

    class _Hangs(_Client):
        def __init__(self, **kwargs):
            super().__init__(**kwargs)
            self.models = SimpleNamespace(generate_content=self._generate)

        def _generate(self, **_):
            if self is BUILT[1]:
                # close() does not wake it: it ends on the request limit the client was built with
                in_flight.set()
                time.sleep(self.kwargs['http_options']['timeout'] / 1000)
                in_flight.clear()
                raise TimeoutError('The read operation timed out')
            overlapped.append(in_flight.is_set())
            return SimpleNamespace(text='seen')

    monkeypatch.setattr(module, 'genai', SimpleNamespace(Client=_Hangs))
    monkeypatch.setattr(module, '_HARD_TIMEOUT', 0.2)
    monkeypatch.setattr(module, '_REQUEST_TIMEOUT_MS', 1_000)
    monkeypatch.setattr(module, 'time', SimpleNamespace(sleep=lambda _: None))

    question = Question()
    question.addContext('data:image/png;base64,' + base64.b64encode(b'image').decode('ascii'))
    question.addQuestion('Describe this image.')
    with chat.calling(chat.resolve_call(glb.config.overlay({'model': 'models/gemini-2.5-flash'}))):
        assert chat.chat(question).getText() == 'seen'
    assert overlapped == [False], 'the retry was sent while the timed-out request was still out'

    glb.endGlobal()


def test_a_refused_fetch_fails_begin_global(monkeypatch):
    server = StandInServer({'google': {'credentialMode': 'apiKey', 'apikey': KEY}}, scopes={'google': {'model': '*'}})
    server.refuse('google', 'not_chosen', 'No connection is chosen for this node')
    glb = _iglobal(monkeypatch, server)

    with pytest.raises(CredentialRefused, match='No connection is chosen'):
        glb.beginGlobal()
    assert BUILT == []


def test_the_node_imports_nothing_of_the_egress_proxy():
    for path in NODE_DIR.glob('*.py'):
        source = path.read_text(encoding='utf-8')
        assert 'ai.credentials' not in source and 'egress_chat' not in source, path.name
