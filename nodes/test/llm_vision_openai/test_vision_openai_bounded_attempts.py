# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""No OpenAI Vision request holding the key and the image runs on past its bound or past the node.

Each attempt sends its request on a thread of its own, which the caller waits
for up to ``HARD_TIMEOUT``. The request itself carries that same timeout, the
caller closes the client of an attempt it gave up on, and ``endGlobal`` closes
the clients of the attempts still out and waits for their threads. These
tests run the node's own chat with the real openai SDK, its transport replaced
by one the API never answers on, and the bounds shrunk so nothing waits long.
"""

import importlib
import importlib.util
import json
import sys
import threading
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
import rocketlib
from rocketlib.config import resolveConfig
from rocketlib.process import MeteredThread

from ai.common.schema import Question
from rocketlib.testing.credentials import StandInServer

openai = pytest.importorskip('openai')
httpx = pytest.importorskip('httpx')

NODE_DIR = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'llm_vision_openai'

KEY = 'sk-test-connection-key'  # gitleaks:allow

#: Seconds the test waits for the chat to end: well past a shrunk bound, far short of the real 30 s.
PATIENCE = 5.0

#: A chat completion answer.
REPLY = {
    'id': 'chatcmpl-1',
    'object': 'chat.completion',
    'created': 0,
    'model': 'gpt-4o',
    'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': 'seen'}, 'finish_reason': 'stop'}],
    'usage': {'prompt_tokens': 3, 'completion_tokens': 1, 'total_tokens': 4},
}


class _Stalled(httpx.BaseTransport):
    """
    A connection the API never answers on.

    The request waits until ``record.release`` is set at the test's end. With
    ``wakes_on_close`` it fails as soon as the transport is closed, as a
    request does whose socket is closed under it; with ``keeps_time`` it fails
    at the request's own read timeout, as a socket read does.
    """

    def __init__(self, record, wakes_on_close: bool, keeps_time: bool):
        """Keep the test's record and how this connection ends a request."""
        self._record = record
        self._wakes_on_close = wakes_on_close
        self._keeps_time = keeps_time
        self.closed = threading.Event()
        record.transports.append(self)

    def handle_request(self, request):
        """Record the request and wait: for the close, the request's own timeout or the test's release."""
        self._record.requests.append(request)
        self._record.sent.set()
        read = request.extensions['timeout'].get('read') if self._keeps_time else None
        deadline = None if read is None else time.monotonic() + read
        while not self._record.release.is_set():
            if self._wakes_on_close and self.closed.is_set():
                raise httpx.ReadError('connection closed', request=request)
            if deadline is not None and time.monotonic() >= deadline:
                raise httpx.ReadTimeout('timed out', request=request)
            self._record.release.wait(0.01)
        raise httpx.ReadError('released by the test', request=request)

    def close(self):
        """Close the connection: a request waiting on it that wakes on close fails."""
        self.closed.set()


def _node(monkeypatch, transport, bounds):
    """
    The node's IGlobal begun with ``transport`` under its OpenAI client, its module and the test's record.

    Args:
        monkeypatch: The test's monkeypatch.
        transport: Builds the transport of one client from the record.
        bounds: The module's bounds to shrink (``HARD_TIMEOUT``, ``CLOSE_JOIN_TIMEOUT``).
    """
    record = SimpleNamespace(requests=[], transports=[], warned=[], sent=threading.Event(), release=threading.Event())
    real = openai.DefaultHttpxClient

    monkeypatch.setitem(sys.modules, 'depends', SimpleNamespace(depends=lambda *_: None))
    package = f'_vision_openai_bounded_{uuid.uuid4().hex[:8]}'
    spec = importlib.util.spec_from_file_location(
        package, NODE_DIR / '__init__.py', submodule_search_locations=[str(NODE_DIR)]
    )
    monkeypatch.setitem(sys.modules, package, importlib.util.module_from_spec(spec))
    spec.loader.exec_module(sys.modules[package])
    vision = importlib.import_module(f'{package}.openai_vision')
    monkeypatch.setattr(
        vision.openai_sdk, 'DefaultHttpxClient', lambda **kwargs: real(transport=transport(record), **kwargs)
    )
    monkeypatch.setattr(vision, 'warning', lambda message, *a, **kw: record.warned.append(str(message)))
    for name, seconds in bounds.items():
        # Not raising: a bound the module does not name yet is simply not shrunk
        monkeypatch.setattr(vision, name, seconds, raising=False)

    cls = importlib.import_module(f'{package}.IGlobal').IGlobal
    cls.server = StandInServer({'openai': {'apikey': KEY}})
    glb = cls()
    glb.glb = SimpleNamespace(
        controlId='c1', id='llm_1', name='llm_1', logicalType='image_vision_openai', physicalType='python',
        capabilities=0, connConfig={},
    )  # fmt: skip
    glb.IEndpoint = SimpleNamespace(endpoint=SimpleNamespace(bag={}))
    glb.beginGlobal()
    return glb, record


def _ask(chat):
    """The question asked on a thread of the test's own; the thread and the outcome it fills in."""
    outcome = SimpleNamespace(answer=None, error=None)

    def ask():
        """Ask one question about an image under the node's default call, keeping its answer or error."""
        question = Question()
        question.addContext('data:image/png;base64,AAAA')
        question.addQuestion('What is in this image?')
        with chat.calling(chat.resolve_call(resolveConfig(rocketlib.getServiceSchema('image_vision_openai'), {}))):
            try:
                outcome.answer = chat.chat(question)
            except Exception as e:
                outcome.error = e

    asker = threading.Thread(target=ask, daemon=True)
    asker.start()
    return asker, outcome


def _node_threads(before):
    """The threads started through the node's ``self.process`` since ``before`` that are still alive."""
    return [t for t in threading.enumerate() if isinstance(t, MeteredThread) and t not in before and t.is_alive()]


def test_each_request_carries_a_timeout_no_larger_than_the_bound(monkeypatch):
    """The request's own connect, read, write and pool timeouts are each set and within HARD_TIMEOUT."""

    def answered(record):
        """A transport the API answers on at once, recording each request."""

        def answer(request):
            record.requests.append(request)
            return httpx.Response(200, headers={'content-type': 'application/json'}, content=json.dumps(REPLY).encode())

        return httpx.MockTransport(answer)

    glb, record = _node(monkeypatch, answered, {'HARD_TIMEOUT': 7.0})
    try:
        asker, outcome = _ask(glb._chat)
        asker.join(PATIENCE)
        assert outcome.error is None and outcome.answer.getText() == 'seen', outcome.error
    finally:
        glb.endGlobal()

    (request,) = record.requests
    timeout = request.extensions['timeout']
    assert set(timeout) == {'connect', 'read', 'write', 'pool'}, timeout
    assert all(value is not None and value <= 7.0 for value in timeout.values()), timeout


def test_an_answer_just_inside_the_attempt_timeout_still_succeeds(monkeypatch):
    """The request's timeout is the node's own attempt timeout, not a shorter one: a slow answer inside it is kept.

    The answer comes after 1.5 s of a 2 s attempt timeout, on the first attempt, with no retry.
    """

    def slow(record):
        """A transport the API answers on after 1.5 s, recording each request."""

        def answer(request):
            record.requests.append(request)
            time.sleep(1.5)
            return httpx.Response(200, headers={'content-type': 'application/json'}, content=json.dumps(REPLY).encode())

        return httpx.MockTransport(answer)

    glb, record = _node(monkeypatch, slow, {'HARD_TIMEOUT': 2.0})
    try:
        asker, outcome = _ask(glb._chat)
        asker.join(PATIENCE)
        assert outcome.error is None and outcome.answer.getText() == 'seen', outcome.error
    finally:
        glb.endGlobal()

    # One attempt, whose request carried exactly the attempt timeout
    (request,) = record.requests
    assert request.extensions['timeout']['read'] == 2.0, request.extensions['timeout']


def test_a_request_that_never_answers_times_out_at_the_bound_and_its_thread_ends(monkeypatch):
    """The chat gives up at HARD_TIMEOUT, and closing the attempt's client ends its request, so no thread is left."""
    before = set(threading.enumerate())
    glb, record = _node(
        monkeypatch, lambda record: _Stalled(record, wakes_on_close=True, keeps_time=False), {'HARD_TIMEOUT': 0.3}
    )
    try:
        started = time.monotonic()
        asker, outcome = _ask(glb._chat)
        asker.join(PATIENCE)
        took = time.monotonic() - started

        assert not asker.is_alive(), f'the chat did not give up at its bound ({PATIENCE}s and still waiting)'
        assert 'timed out' in str(outcome.error).lower(), outcome.error
        # Two attempts of 0.3 s with the 1 s retry delay between them
        assert took < PATIENCE, took
        # Each attempt the chat gave up on had its client closed, which ended its request
        assert record.transports and all(t.closed.is_set() for t in record.transports)
        for thread in _node_threads(before):
            thread.join(1.0)
        assert _node_threads(before) == [], 'an attempt the chat gave up on is still running'
    finally:
        record.release.set()
        glb.endGlobal()


def test_end_global_closes_the_client_of_a_request_in_flight_and_its_thread_ends(monkeypatch):
    """The node's endGlobal closes the client of the attempt still out, waits for its thread, and no retry is sent."""
    before = set(threading.enumerate())
    glb, record = _node(
        monkeypatch,
        lambda record: _Stalled(record, wakes_on_close=True, keeps_time=True),
        {'HARD_TIMEOUT': 10.0, 'CLOSE_JOIN_TIMEOUT': 1.0},
    )
    try:
        asker, outcome = _ask(glb._chat)
        assert record.sent.wait(PATIENCE), 'the request was never sent'

        started = time.monotonic()
        glb.endGlobal()
        took = time.monotonic() - started

        (transport,) = record.transports
        assert transport.closed.is_set(), 'endGlobal left the client of the request in flight open'
        assert took < 2.0, took
        assert _node_threads(before) == [], 'a thread of the node is alive after endGlobal'

        asker.join(PATIENCE)
        assert not asker.is_alive() and outcome.error is not None
        # The request ended by the close is not retried: the node is ending
        assert len(record.requests) == 1, len(record.requests)
    finally:
        record.release.set()


def test_no_thread_of_the_node_is_alive_after_end_global_when_closing_cannot_wake_a_request(monkeypatch):
    """A request the close does not wake still ends at its own timeout, so endGlobal leaves no thread behind."""
    before = set(threading.enumerate())
    glb, record = _node(
        monkeypatch, lambda record: _Stalled(record, wakes_on_close=False, keeps_time=True), {'HARD_TIMEOUT': 0.3}
    )
    try:
        asker, outcome = _ask(glb._chat)
        asker.join(PATIENCE)
        glb.endGlobal()

        assert _node_threads(before) == [], 'a thread of the node is alive after endGlobal'
        assert not asker.is_alive() and 'timed out' in str(outcome.error).lower(), outcome.error
    finally:
        record.release.set()
