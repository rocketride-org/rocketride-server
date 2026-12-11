# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================


"""Mocked Desearch request and lane tests, without provider credentials or network."""

import importlib
import importlib.util
import json
import sys
import traceback
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import requests

_CANARY = 'fake-desearch-canary'
_PUBLIC_URL = 'https://example.com/'


@pytest.fixture(scope='module')
def backend():
    """Load the backend with a URL checker stub when the engine is unavailable."""
    if importlib.util.find_spec('rocketlib') is not None:
        return importlib.import_module('nodes.search_desearch.desearch_search')

    # Load only the standalone backend, without replacing the nodes package or
    # leaving temporary modules behind in the shared pytest session.
    path = Path(__file__).resolve().parents[1] / 'src/nodes/search_desearch/desearch_search.py'
    spec = importlib.util.spec_from_file_location('desearch_backend_for_test', path)
    module = importlib.util.module_from_spec(spec)
    with pytest.MonkeyPatch.context() as patch:
        patch.setitem(sys.modules, 'ai.common.utils', SimpleNamespace(validate_public_url=None))
        spec.loader.exec_module(module)
    return module


@pytest.fixture(autouse=True)
def mock_request(monkeypatch):
    get = MagicMock()
    monkeypatch.setattr(requests, 'get', get)
    return get


@pytest.fixture(autouse=True)
def mock_url_check(backend, monkeypatch):
    def validate(url):
        if url != _PUBLIC_URL:
            raise ValueError('invalid or non-public URL')
        return url

    monkeypatch.setattr(backend, 'validate_public_url', validate)


def test_web_search_maps_results_and_sends_offset(backend, mock_request):
    mock_request.return_value = SimpleNamespace(
        status_code=200,
        json=lambda: {
            'data': [
                {'title': 'One', 'link': _PUBLIC_URL, 'snippet': 'An excerpt'},
                {'title': 'Two', 'link': _PUBLIC_URL},
                {'title': 'Private', 'link': 'http://127.0.0.1/'},
                {'title': 'Missing URL'},
                None,
            ]
        },
    )

    assert backend.DesearchSearch(_CANARY, 100).search('climate & energy') == [
        {'title': 'One', 'url': _PUBLIC_URL, 'snippet': 'An excerpt'},
        {'title': 'Two', 'url': _PUBLIC_URL, 'snippet': ''},
    ]
    mock_request.assert_called_once_with(
        'https://api.desearch.ai/web',
        params={'query': 'climate & energy', 'start': 100},
        headers={'Authorization': _CANARY},
        timeout=30,
        allow_redirects=False,
    )


def test_web_search_returns_empty_results(backend, mock_request):
    mock_request.return_value = SimpleNamespace(status_code=200, json=lambda: {'data': []})
    assert backend.DesearchSearch(_CANARY, 0).search('query') == []


@pytest.mark.parametrize(
    ('status', 'message'),
    [
        (301, 'request failed'),
        (401, 'authentication failed'),
        (402, 'insufficient balance'),
        (429, 'rate limit exceeded'),
        (503, 'request failed'),
    ],
)
def test_http_errors_omit_provider_body_and_credentials(backend, mock_request, status, message):
    response = MagicMock(status_code=status, text=_CANARY)
    mock_request.return_value = response
    with pytest.raises(RuntimeError, match=message) as exc:
        backend.DesearchSearch(_CANARY, 0).search('query')
    assert _CANARY not in ''.join(traceback.format_exception(exc.value))
    response.json.assert_not_called()
    mock_request.assert_called_once()


@pytest.mark.parametrize(
    ('error', 'expected'),
    [
        (requests.Timeout, TimeoutError),
        (requests.ConnectionError, RuntimeError),
        (requests.exceptions.InvalidHeader, RuntimeError),
    ],
)
def test_transport_errors_omit_credentials(backend, mock_request, error, expected):
    mock_request.side_effect = error(_CANARY)
    with pytest.raises(expected, match='Desearch request') as exc:
        backend.DesearchSearch(_CANARY, 0).search('query')
    assert _CANARY not in ''.join(traceback.format_exception(exc.value))


@pytest.mark.parametrize('payload', [None, [], {'data': 'bad'}])
def test_malformed_results_raise_an_error(backend, mock_request, payload):
    mock_request.return_value = SimpleNamespace(status_code=200, json=lambda: payload)
    with pytest.raises(RuntimeError, match='invalid results payload'):
        backend.DesearchSearch(_CANARY, 0).search('query')


def test_invalid_json_does_not_expose_body(backend, mock_request):
    mock_request.return_value = SimpleNamespace(status_code=200, json=MagicMock(side_effect=ValueError(_CANARY)))
    with pytest.raises(RuntimeError, match='invalid JSON') as exc:
        backend.DesearchSearch(_CANARY, 0).search('query')
    assert _CANARY not in ''.join(traceback.format_exception(exc.value))


@pytest.mark.parametrize('expect_json', [True, False, None])
def test_question_emits_answers_and_text(mock_request, expect_json):
    pytest.importorskip('rocketlib')
    from ai.common.schema import Question
    from nodes.search_desearch import IInstance
    from nodes.search_desearch.desearch_search import DesearchSearch

    mock_request.return_value = SimpleNamespace(
        status_code=200,
        json=lambda: {'data': [{'title': 'Example', 'link': _PUBLIC_URL, 'snippet': ''}]},
    )
    question = Question(questions=[{'text': '  query  '}], expectJson=expect_json)
    instance = MagicMock()
    instance.IGlobal.search = DesearchSearch(_CANARY, 0)
    instance.instance.hasListener.side_effect = {'answers': True, 'text': True, 'questions': False}.__getitem__

    IInstance.writeQuestions(instance, question)

    expected = {'results': [{'title': 'Example', 'url': _PUBLIC_URL, 'snippet': ''}]}
    answer = instance.instance.writeAnswers.call_args.args[0]
    assert (answer.answer if expect_json else json.loads(answer.answer)) == expected
    assert json.loads(instance.instance.writeText.call_args.args[0]) == expected
    assert mock_request.call_args.kwargs['params']['query'] == 'query'
    instance.instance.writeQuestions.assert_not_called()
    instance.preventDefault.assert_called_once_with()


@pytest.mark.parametrize('questions', [None, [], [{'text': '  '}], [{'text': 'one'}, {'text': 'two'}]])
def test_invalid_question_fails_before_request(mock_request, questions):
    pytest.importorskip('rocketlib')
    from ai.common.schema import Question
    from nodes.search_desearch import IInstance

    with pytest.raises(ValueError, match='provide one non-empty question'):
        IInstance.writeQuestions(MagicMock(), Question(questions=questions))
    mock_request.assert_not_called()
