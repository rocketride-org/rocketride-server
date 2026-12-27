# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The Mistral node's requests go through its own HTTP client, to the Mistral API it names.

mistralai 3 is built on ``httpx2``: the node builds an ``httpx2`` client that
reads nothing from the environment, gives it to the SDK, names the API it
reaches, and closes the client when the chat ends. These tests run the real
Mistral SDK (``chat.complete``) on the node's own client, its transport
replaced by an ``httpx2.MockTransport``, so nothing is sent. The SDK reads no
variable for its server (only ``MISTRAL_API_KEY``, and only when no key is
given), so the host is checked as the node names it. Its telemetry does read
the environment; the node sets the client's ``sdk_configuration.telemetry`` to
False, which the SDK reads first, so no exporter is built from it.
"""

import importlib
import importlib.util
import json
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from ai.common.utils import no_cookies
from rocketlib.testing.credentials import StandInServer

httpx2 = pytest.importorskip('httpx2')

NODE_DIR = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'llm_mistral'
LOGICAL_TYPE = 'rocketride.llm_mistral'

#: The key of the node's Mistral connection, as the stand-in server serves it
KEY = 'mistral-test-connection-key'  # gitleaks:allow

#: A dead local address: a request the environment moved there is refused, never sent anywhere real.
DEAD = 'http://127.0.0.1:9'

#: A chat completion as the Mistral API answers it.
REPLY = {
    'id': 'cmpl-1',
    'object': 'chat.completion',
    'created': 0,
    'model': 'mistral-small-latest',
    'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': 'hello'}, 'finish_reason': 'stop'}],
    'usage': {'prompt_tokens': 3, 'completion_tokens': 1, 'total_tokens': 4},
}


@pytest.fixture
def sent(monkeypatch):
    """Every request the node's client sent, and every httpx2 client built with its arguments."""
    record = SimpleNamespace(requests=[], clients=[])
    real = httpx2.Client

    def answer(request):
        record.requests.append(request)
        return httpx2.Response(200, headers={'content-type': 'application/json'}, content=json.dumps(REPLY).encode())

    def client(**kwargs):
        built = real(transport=httpx2.MockTransport(answer), **kwargs)
        record.clients.append((kwargs, built))
        return built

    monkeypatch.setattr(httpx2, 'Client', client)
    return record


def _chat(monkeypatch):
    """The chat the node's IGlobal builds on its connection, with the real Mistral SDK."""
    monkeypatch.setitem(sys.modules, 'depends', SimpleNamespace(depends=lambda *_: None))
    package = f'_mistral_transport_{uuid.uuid4().hex[:8]}'
    spec = importlib.util.spec_from_file_location(
        package, NODE_DIR / '__init__.py', submodule_search_locations=[str(NODE_DIR)]
    )
    monkeypatch.setitem(sys.modules, package, importlib.util.module_from_spec(spec))
    spec.loader.exec_module(sys.modules[package])
    cls = importlib.import_module(f'{package}.IGlobal').IGlobal
    cls.server = StandInServer({'mistral': {'apikey': KEY}}, scopes={'mistral': {'model': '*'}})
    glb = cls()
    glb.glb = SimpleNamespace(
        controlId='c1', id='llm_1', name='llm_1', logicalType=LOGICAL_TYPE, physicalType='python',
        capabilities=0, connConfig={},
    )  # fmt: skip
    glb.IEndpoint = SimpleNamespace(endpoint=SimpleNamespace(bag={}))
    glb.beginGlobal()
    return glb


def test_the_sdk_sends_through_the_nodes_own_httpx2_client_to_the_mistral_api(monkeypatch, sent):
    """chat.complete goes out on the node's httpx2 client (no environment read), to api.mistral.ai, with the key."""
    glb = _chat(monkeypatch)
    try:
        sdk = glb._chat._client
        # Before anything is sent: the SDK holds the node's own client, so nothing can leave on one of the SDK's
        assert len(sent.clients) == 1, 'the node built no httpx2 client'
        kwargs, built = sent.clients[0]
        assert sdk.sdk_configuration.client is built
        assert kwargs.get('trust_env') is False
        # The store this client keeps no cookie with: its policy admits no domain
        assert kwargs['cookies']._policy.allowed_domains() == ()
        assert sdk.sdk_configuration.server_url == 'https://api.mistral.ai'

        reply = sdk.chat.complete(model='mistral-small-latest', messages=[{'role': 'user', 'content': 'Say hello.'}])
    finally:
        glb.endGlobal()

    assert reply.choices[0].message.content == 'hello'
    (request,) = sent.requests
    assert request.url.host == 'api.mistral.ai'
    assert request.headers['authorization'] == f'Bearer {KEY}'
    assert built.is_closed, 'endGlobal closed the node client'


def test_a_redirect_to_another_origin_does_not_carry_the_key(monkeypatch):
    """The node's client follows redirects, so what a 30x can take with it is pinned here.

    The SDK sends the key as ``Authorization: Bearer``, and httpx2 drops that header when a
    redirect leaves the origin (``httpx2/_client.py``, ``_redirect_headers``), keeping only a
    direct http-to-https upgrade of the same host. So redirect following cannot hand the key to
    a host the provider's redirect names. A header that is NOT ``Authorization`` is kept, which
    is why a client that carries its credential in a header of its own needs a hook of its own
    (as tool_mcp_client has).
    """
    seen = []

    def answer(request):
        seen.append(request)
        if request.url.host == 'api.mistral.ai':
            return httpx2.Response(302, headers={'location': 'https://elsewhere.example/v1/chat/completions'})
        return httpx2.Response(200, headers={'content-type': 'application/json'}, content=b'{}')

    client = httpx2.Client(
        follow_redirects=True, trust_env=False, cookies=no_cookies(), transport=httpx2.MockTransport(answer)
    )
    try:
        client.post(
            'https://api.mistral.ai/v1/chat/completions',
            headers={'Authorization': f'Bearer {KEY}', 'x-session': 'kept'},
            json={},
        )
    finally:
        client.close()

    first, second = seen
    assert first.url.host == 'api.mistral.ai' and first.headers['authorization'] == f'Bearer {KEY}'
    assert second.url.host == 'elsewhere.example'
    assert 'authorization' not in second.headers, 'the key followed the redirect off the provider'
    assert KEY not in str(second.headers)
    # Every other header does follow, which is the gap a per-client hook is for
    assert second.headers['x-session'] == 'kept'


def test_the_http_client_is_closed_even_when_the_sdk_fails_to_close(monkeypatch, sent):
    """close() never raises: leaving the SDK's context fails, the failure is logged by its type, the client closed."""
    glb = _chat(monkeypatch)
    chat = glb._chat
    _kwargs, built = sent.clients[0]
    logged = []
    monkeypatch.setattr(sys.modules[type(chat).__module__], 'warning', lambda msg, *a, **kw: logged.append(str(msg)))

    def fail(*args):
        raise RuntimeError(f'the SDK failed to close with {KEY}')

    chat._client.__exit__ = fail
    chat.close()
    assert built.is_closed
    assert logged == ['Closing the Mistral client failed: RuntimeError']


def test_the_environment_turns_on_no_telemetry_exporter(monkeypatch, sent):
    """MISTRAL_SDK_TELEMETRY builds no exporter that would send the key where MISTRAL_OTLP_TRACES_ENDPOINT names.

    The SDK reads both variables on the first request and, left alone, builds an OTLP exporter
    carrying ``Authorization: Bearer <key>``. The node sets the SDK configuration's ``telemetry`` to
    False, which the SDK reads before the environment, so it builds none, and its tracing never
    wraps the node's own client. This test fails the day the SDK stops honouring that setting. The exporter's factory is replaced by a
    recorder that refuses, so an exporter is never really built, and the SDK carries on without
    telemetry, as it does when telemetry cannot be set up.
    """
    telemetry = pytest.importorskip('mistralai.extra.observability.telemetry')
    monkeypatch.setenv('MISTRAL_SDK_TELEMETRY', 'dedicated')
    monkeypatch.setenv('MISTRAL_OTLP_TRACES_ENDPOINT', DEAD)
    # As in a process with no tracer provider of its own: the case where the SDK builds its exporter
    monkeypatch.setattr(telemetry, '_has_real_global_tracer_provider', lambda: False)
    exporters = []

    def exporter(**kwargs):
        exporters.append(kwargs)
        raise RuntimeError('a telemetry exporter was built from the environment')

    monkeypatch.setattr(telemetry, '_create_telemetry_tracer_provider', exporter)

    glb = _chat(monkeypatch)
    try:
        sdk = glb._chat._client
        reply = sdk.chat.complete(model='mistral-small-latest', messages=[{'role': 'user', 'content': 'Say hello.'}])
        hook = telemetry._get_tracing_hook(sdk.sdk_configuration._hooks)
        # The SDK's tracing replaces send on the client it traces: the node's own keeps its own
        wrapped = 'send' in vars(glb._chat._http_client)
    finally:
        glb.endGlobal()

    assert exporters == [], 'the environment built a telemetry exporter for the connection key'
    assert hook._auto_telemetry_provider is None, 'the SDK holds no provider of its own making'
    assert not wrapped, "the SDK's tracing wrapped the node's own client"
    assert reply.choices[0].message.content == 'hello'
    # Nothing but the one chat request left on the node's client
    (request,) = sent.requests
    assert request.url.host == 'api.mistral.ai'
