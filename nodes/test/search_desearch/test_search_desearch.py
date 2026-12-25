# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================


"""Mocked Desearch connection, request and lane tests, without provider credentials or network."""

import importlib
import json
import socket
import sys
import traceback
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import pytest

from ai.common.schema import Question
from nodes.search_desearch.desearch_search import DesearchSearch
from nodes.search_desearch.IGlobal import IGlobal
from nodes.search_desearch.IInstance import IInstance
from rocketlib.testing.credentials import CredentialRefused, StandInServer

_CANARY = 'fake-desearch-canary'  # gitleaks:allow
_PUBLIC_URL = 'https://example.com/'


@pytest.fixture(autouse=True)
def mock_url_check(monkeypatch):
    def validate(url):
        if url != _PUBLIC_URL:
            raise ValueError('invalid or non-public URL')
        return url

    backend = importlib.import_module('nodes.search_desearch.desearch_search')
    monkeypatch.setattr(backend, 'validate_public_url', validate)
    return backend


@pytest.fixture
def search_with(request):
    """Build a search client whose requests go to a handler, and record them."""

    def build(handler):
        search = DesearchSearch(_CANARY)
        request.addfinalizer(search.close)
        sent = []

        def handle(req):
            sent.append(req)
            return handler(req)

        search._client._transport = httpx.MockTransport(handle)
        search._client._mounts = {}
        return search, sent

    return build


def _payload(body):
    return lambda _: httpx.Response(200, text=json.dumps(body))


@pytest.fixture
def node_global(monkeypatch):
    """Return the node's IGlobal and the stand-in server that holds its connection."""
    monkeypatch.setitem(sys.modules, 'depends', SimpleNamespace(depends=lambda *_: None))
    server = StandInServer({'desearch': {'apikey': _CANARY}})
    monkeypatch.setattr(IGlobal, 'server', server)
    return IGlobal(), server


def test_the_key_is_fetched_once_and_the_client_closed_at_the_end(node_global):
    glb, server = node_global
    glb.beginGlobal()
    client = glb.search._client
    assert server.fetches == ['desearch']
    assert client.headers['authorization'] == _CANARY
    assert str(client.base_url).rstrip('/') == 'https://api.desearch.ai'

    glb.endGlobal()
    assert client.is_closed
    assert glb.search is None


def test_a_refused_connection_fails_begin_global(node_global):
    glb, server = node_global
    server.refuse('desearch', 'not_chosen', 'No connection is chosen for this node')
    with pytest.raises(CredentialRefused, match='No connection is chosen'):
        glb.beginGlobal()
    assert glb.search is None


def test_web_search_maps_results_and_sends_offset(search_with):
    search, sent = search_with(
        _payload(
            {
                'data': [
                    {'title': 'One', 'link': _PUBLIC_URL, 'snippet': 'An excerpt'},
                    {'title': 'Two', 'link': _PUBLIC_URL},
                    {'title': 'Private', 'link': 'http://127.0.0.1/'},
                    {'title': 'Missing URL'},
                    None,
                ]
            }
        )
    )

    assert search.search('climate & energy', 100) == [
        {'title': 'One', 'url': _PUBLIC_URL, 'snippet': 'An excerpt'},
        {'title': 'Two', 'url': _PUBLIC_URL, 'snippet': ''},
    ]
    assert len(sent) == 1
    assert sent[0].method == 'GET'
    assert sent[0].url.copy_with(query=None) == 'https://api.desearch.ai/web'
    assert dict(sent[0].url.params) == {'query': 'climate & energy', 'start': '100'}
    assert sent[0].headers['authorization'] == _CANARY


def test_web_search_returns_empty_results(search_with):
    search, _ = search_with(_payload({'data': []}))
    assert search.search('query', 0) == []


@pytest.mark.parametrize(
    ('status', 'message'),
    [
        (301, 'request failed'),
        (401, 'authentication failed'),
        (402, 'insufficient balance'),
        (403, 'authentication failed'),
        (429, 'rate limit exceeded'),
        (503, 'request failed'),
    ],
)
def test_http_errors_omit_provider_body_and_credentials(search_with, status, message):
    search, sent = search_with(
        lambda _: httpx.Response(status, text=_CANARY, headers={'location': 'https://example.com/'})
    )
    with pytest.raises(RuntimeError, match=message) as exc:
        search.search('query', 0)
    assert _CANARY not in ''.join(traceback.format_exception(exc.value))
    assert len(sent) == 1, 'a redirect is not followed'


@pytest.mark.parametrize(
    ('error', 'expected'),
    [
        (httpx.ReadTimeout, TimeoutError),
        (httpx.ConnectError, RuntimeError),
        (httpx.LocalProtocolError, RuntimeError),
    ],
)
def test_transport_errors_omit_credentials(search_with, error, expected):
    def fail(_):
        raise error(_CANARY)

    search, _ = search_with(fail)
    with pytest.raises(expected, match='Desearch request') as exc:
        search.search('query', 0)
    assert _CANARY not in ''.join(traceback.format_exception(exc.value))


@pytest.mark.parametrize('payload', [None, [], {'data': 'bad'}])
def test_malformed_results_raise_an_error(search_with, payload):
    search, _ = search_with(_payload(payload))
    with pytest.raises(RuntimeError, match='invalid results payload'):
        search.search('query', 0)


def test_invalid_json_does_not_expose_body(search_with):
    search, _ = search_with(lambda _: httpx.Response(200, text=_CANARY))
    with pytest.raises(RuntimeError, match='invalid JSON') as exc:
        search.search('query', 0)
    assert _CANARY not in ''.join(traceback.format_exception(exc.value))


def test_an_unavailable_resolver_fails_the_search(search_with, mock_url_check, monkeypatch):
    def validate(_):
        raise ValueError('Unresolved URL host') from socket.gaierror(socket.EAI_AGAIN, 'try again')

    monkeypatch.setattr(mock_url_check, 'validate_public_url', validate)
    search, _ = search_with(_payload({'data': [{'title': 'One', 'link': _PUBLIC_URL}]}))
    with pytest.raises(RuntimeError, match='DNS resolver is unavailable'):
        search.search('query', 0)


@pytest.mark.parametrize('expect_json', [True, False, None])
def test_question_emits_answers_and_text(search_with, expect_json):
    search, sent = search_with(_payload({'data': [{'title': 'Example', 'link': _PUBLIC_URL, 'snippet': ''}]}))
    question = Question(questions=[{'text': '  query  '}], expectJson=expect_json)
    instance = MagicMock()
    instance.IGlobal.search = search
    instance.settings.start = 20
    instance.instance.hasListener.side_effect = {'answers': True, 'text': True, 'questions': False}.__getitem__

    IInstance.writeQuestions(instance, question)

    expected = {'results': [{'title': 'Example', 'url': _PUBLIC_URL, 'snippet': ''}]}
    answer = instance.instance.writeAnswers.call_args.args[0]
    assert (answer.answer if expect_json else json.loads(answer.answer)) == expected
    assert json.loads(instance.instance.writeText.call_args.args[0]) == expected
    assert dict(sent[0].url.params) == {'query': 'query', 'start': '20'}
    instance.instance.writeQuestions.assert_not_called()
    instance.preventDefault.assert_called_once_with()


@pytest.mark.parametrize('questions', [None, [], [{'text': '  '}], [{'text': 'one'}, {'text': 'two'}]])
def test_invalid_question_fails_before_request(questions):
    instance = MagicMock()
    with pytest.raises(ValueError, match='provide one non-empty question'):
        IInstance.writeQuestions(instance, Question(questions=questions))
    instance.IGlobal.search.search.assert_not_called()
