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


def _call_with_a_slow_first_request(monkeypatch, first, request_ms, retry=None):
    """Run one vision call whose first request runs ``first()``, a retry ``retry()``; return its text or error, and the requests sent."""
    from rocketlib.process import ProcessApi
    from ai.common.schema import Question

    server = StandInServer({'google': {'credentialMode': 'apiKey', 'apikey': KEY}}, scopes={'google': {'model': '*'}})
    glb = _iglobal(monkeypatch, server)
    monkeypatch.setattr(type(glb), 'process', ProcessApi(), raising=False)
    glb.beginGlobal()
    chat = glb._chat
    module = sys.modules[type(chat).__module__]
    sent = []

    class _Slow(_Client):
        def __init__(self, **kwargs):
            super().__init__(**kwargs)
            self.models = SimpleNamespace(generate_content=self._generate)

        def _generate(self, **_):
            sent.append(self)
            if len(sent) == 1:
                return first()
            return retry() if retry else SimpleNamespace(text='retried')

    monkeypatch.setattr(module, 'genai', SimpleNamespace(Client=_Slow))
    monkeypatch.setattr(module, '_HARD_TIMEOUT', 0.2)
    monkeypatch.setattr(module, '_REQUEST_TIMEOUT_MS', request_ms)
    monkeypatch.setattr(module, 'time', SimpleNamespace(sleep=lambda _: None))

    question = Question()
    question.addContext('data:image/png;base64,' + base64.b64encode(b'image').decode('ascii'))
    question.addQuestion('Describe this image.')
    try:
        with chat.calling(chat.resolve_call(glb.config.overlay({'model': 'models/gemini-2.5-flash'}))):
            outcome = chat.chat(question).getText()
    except Exception as e:
        outcome = e
    glb.endGlobal()
    return outcome, sent


def test_a_timed_out_request_has_ended_before_the_retry_starts(monkeypatch):
    """The first request ends on its own timeout during the wait; the retry starts only after it."""
    import threading
    import time

    in_flight = threading.Event()
    overlapped = []

    def first():
        # It ends on its own while the caller waits, long before the request limit
        in_flight.set()
        time.sleep(0.5)
        in_flight.clear()
        raise TimeoutError('The read operation timed out')

    def retry():
        overlapped.append(in_flight.is_set())
        return SimpleNamespace(text='retried')

    outcome, sent = _call_with_a_slow_first_request(monkeypatch, first, 30_000, retry)

    assert outcome == 'retried'
    assert len(sent) == 2
    assert overlapped == [False], 'the retry was sent while the timed-out request was still out'


def test_an_answer_that_arrives_during_the_wait_is_used_and_not_sent_again(monkeypatch):
    """A first request that answers between the two limits is the answer: no second request for the same frame."""
    import time

    def first():
        time.sleep(0.5)
        return SimpleNamespace(text='late but here')

    outcome, sent = _call_with_a_slow_first_request(monkeypatch, first, 30_000)

    assert outcome == 'late but here'
    assert len(sent) == 1, 'the frame was sent again although its first request answered'


def test_a_request_still_out_after_its_own_limit_is_not_retried(monkeypatch):
    """A first request that outlives both limits gets no retry: only one paid request is ever out."""
    import threading

    release = threading.Event()

    def first():
        release.wait(10)
        return SimpleNamespace(text='too late')

    try:
        outcome, sent = _call_with_a_slow_first_request(monkeypatch, first, 200)
    finally:
        release.set()

    assert isinstance(outcome, Exception) and 'timed out' in str(outcome).lower()
    assert len(sent) == 1, 'a retry was sent while the first request was still out'


def test_a_refused_fetch_fails_begin_global(monkeypatch):
    server = StandInServer({'google': {'credentialMode': 'apiKey', 'apikey': KEY}}, scopes={'google': {'model': '*'}})
    server.refuse('google', 'not_chosen', 'No connection is chosen for this node')
    glb = _iglobal(monkeypatch, server)

    with pytest.raises(CredentialRefused, match='No connection is chosen'):
        glb.beginGlobal()
    assert BUILT == []


def test_the_node_imports_nothing_of_the_egress_proxy():
    """Nothing of the egress proxy; from ``egress_chat`` only the provider-message sanitizer, for the run log."""
    for path in NODE_DIR.glob('*.py'):
        source = path.read_text(encoding='utf-8')
        assert 'ai.credentials' not in source, path.name
        named = [line.strip() for line in source.splitlines() if 'egress_chat' in line]
        assert all(line == 'from ai.common.egress_chat import sanitize_provider_message' for line in named), path.name
