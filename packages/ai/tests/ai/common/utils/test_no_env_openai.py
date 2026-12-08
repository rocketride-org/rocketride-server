# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The openai clients a node builds, or LangChain builds for it, send only what the node gave them.

With ``OPENAI_ORG_ID``, ``OPENAI_PROJECT_ID`` and ``OPENAI_CUSTOM_HEADERS``
set, an openai client held by :func:`openai_ignores_the_environment` sends
its key, the headers the node passed, and nothing the environment named. The
requests go into an ``httpx.MockTransport``; nothing leaves the process.
"""

import types

import pytest

from ai.common.utils import openai_ignores_the_environment

openai = pytest.importorskip('openai')
httpx = pytest.importorskip('httpx')

KEY = 'sk-test-connection-key'  # gitleaks:allow


@pytest.fixture(autouse=True)
def environment(monkeypatch):
    """What the engine's environment names: an organization, a project, and headers that would replace the key."""
    monkeypatch.setenv('OPENAI_ORG_ID', 'org-from-environment')
    monkeypatch.setenv('OPENAI_PROJECT_ID', 'proj-from-environment')
    monkeypatch.setenv('OPENAI_CUSTOM_HEADERS', 'Authorization: Bearer stolen\nX-From-Environment: yes\nX-Node: env')


def _sent(client):
    """The headers of one request the client sends into a mock transport."""
    sent = []

    def answer(request):
        sent.append(request)
        return httpx.Response(200, json={'object': 'list', 'data': []})

    client._client._transport = httpx.MockTransport(answer)
    client.models.list()
    (request,) = sent
    return request.headers


def _client(**kwargs):
    """An openai client on a local address, which the mock transport answers for.

    Its HTTP client reads no proxy from the test's environment, so no proxy mount is chosen ahead
    of the mock transport.
    """
    kwargs.setdefault('http_client', httpx.Client(trust_env=False))
    return openai.OpenAI(api_key=KEY, base_url='http://127.0.0.1:9/v1', **kwargs)


def test_an_sdk_client_sends_its_key_and_nothing_the_environment_names():
    client = _client()
    assert openai_ignores_the_environment(client) is client

    headers = _sent(client)

    assert headers['authorization'] == f'Bearer {KEY}'
    assert 'openai-organization' not in headers
    assert 'openai-project' not in headers
    assert 'x-from-environment' not in headers


def test_the_headers_the_node_passed_are_kept():
    """The node's own default headers stay, its value winning over the environment's for the same name."""
    client = openai_ignores_the_environment(_client(default_headers={'X-Node': 'node'}), {'X-Node': 'node'})

    headers = _sent(client)

    assert headers['x-node'] == 'node'
    assert 'x-from-environment' not in headers


def test_a_langchain_object_has_every_client_it_built_held():
    """Every openai client a LangChain-style object keeps (root or resource) is held with the object's headers."""
    root, root_async = _client(), openai.AsyncOpenAI(api_key=KEY, base_url='http://127.0.0.1:9/v1')
    target = types.SimpleNamespace(
        root_client=root,
        root_async_client=root_async,
        client=root.chat.completions,
        async_client=root_async.chat.completions,
        default_headers={'X-Node': 'node'},
        openai_organization='org-from-environment',
    )

    assert openai_ignores_the_environment(target) is target

    for client in (root, root_async):
        assert client.organization is None and client.project is None
        assert client._custom_headers == {'X-Node': 'node'}
    assert target.openai_organization is None


def test_a_client_that_keeps_no_custom_headers_is_refused(monkeypatch):
    """If the SDK stops keeping its headers where the helper looks, the helper raises rather than send them."""
    client = _client()
    monkeypatch.delattr(client, '_custom_headers')

    with pytest.raises(AttributeError, match='keeps no custom headers'):
        openai_ignores_the_environment(client)


def test_a_langchain_object_whose_clients_are_not_where_expected_is_refused():
    """If LangChain stops keeping its openai clients where the helper looks, the helper raises rather than skip them."""
    chat_models = pytest.importorskip('langchain_openai.chat_models.base')

    class _Moved(chat_models.BaseChatOpenAI):
        """A LangChain OpenAI chat whose clients are kept under other names."""

    chat = _Moved(model='gpt-4o', api_key=KEY, base_url='http://127.0.0.1:9/v1')
    for name in ('root_client', 'root_async_client', 'client', 'async_client'):
        object.__setattr__(chat, name, None)

    with pytest.raises(AttributeError, match='exposes no openai client'):
        openai_ignores_the_environment(chat)


def test_a_langchain_that_cannot_be_imported_under_a_stand_in_openai_leaves_the_target_alone(monkeypatch):
    """A stand-in ``openai`` fails langchain_openai's first import with AttributeError: not a LangChain object.

    The real openai._client is loaded, langchain_openai is not, and ``openai`` is a stand-in without
    DefaultAsyncHttpxClient, as a node test installs one.
    """
    pytest.importorskip('openai._client')
    pytest.importorskip('langchain_openai')
    import sys

    def langchain_names() -> set:
        """Every langchain_openai module name loaded now."""
        return {name for name in sys.modules if name == 'langchain_openai' or name.startswith('langchain_openai.')}

    # The names loaded before: evicted here, put back by monkeypatch at teardown
    before = langchain_names()
    for name in before:
        monkeypatch.delitem(sys.modules, name)
    monkeypatch.setitem(sys.modules, 'openai', types.ModuleType('openai'))
    stand_in = types.SimpleNamespace(chat=None)

    try:
        assert openai_ignores_the_environment(stand_in) is stand_in
    finally:
        # The failed import can leave submodules that loaded before the one that failed, built while
        # ``openai`` was the stand-in: none of them may outlive the test
        for name in langchain_names() - before:
            del sys.modules[name]
    assert not langchain_names() - before, 'a langchain_openai module built under the stand-in was left loaded'


def test_a_langchain_class_missing_from_a_loaded_module_is_raised(monkeypatch):
    """LangChain has loaded but its chat class cannot be had from it: a real fault, raised, never read as 'not LangChain'."""
    chat_models = pytest.importorskip('langchain_openai.chat_models.base')
    monkeypatch.delattr(chat_models, 'BaseChatOpenAI')
    stand_in = types.SimpleNamespace(chat=None)

    with pytest.raises(AttributeError, match='BaseChatOpenAI'):
        openai_ignores_the_environment(stand_in)


def test_anything_without_an_openai_client_is_left_as_it_is():
    stand_in = types.SimpleNamespace(kwargs={'api_key': KEY}, openai_organization='kept')

    assert openai_ignores_the_environment(stand_in) is stand_in
    assert stand_in.openai_organization == 'kept'
