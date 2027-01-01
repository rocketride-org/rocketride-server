# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The Accessibility Describe node fails a call with its own sentence; the provider's text reaches only the log.

The node words its own errors (``_format_user_error``): the provider's text only
chooses the sentence, an ``ExplainedError``, which is the whole error the run
shows. The text can name a masked key, a project and a URL with a token in its
query, so it is written to the run log through ``sanitize_provider_message`` and
nowhere else, and the sentence is raised unchained, so no traceback shows the
provider's raw error. These tests answer the node's real request with what the
Gemini API answers (a refused key, a rate limit, a 403 no sentence covers), raised
by google-genai as it is for the API, and make the client's construction fail
with provider-like text, and read the error, its whole traceback and the log.
"""

import importlib
import importlib.util
import json
import sys
import traceback
import uuid
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from ai.common.schema import Question
from ai.common.util import ExplainedError
from nodes.core import gemini_http
from rocketlib.testing.credentials import StandInServer

pytest.importorskip('google.genai')

NODE_DIR = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'accessibility_describe'

KEY = 'gemini-test-connection-key'  # gitleaks:allow

#: The part of a key the provider echoes back; it must reach nothing the node shows.
MASKED = 'abc***xyz'

#: The token in the query of the URL the provider names; it must reach nothing the node shows.
TOKEN = 'tok3nVALUE9'

#: A 403 no fixed sentence covers, its message naming a masked key and a URL with a token in its query.
REFUSAL = {
    'error': {
        'code': 403,
        'message': (
            f'Permission denied on project 123456789 for key sk-{MASKED}. Enable it at '
            f'https://console.developers.google.com/apis/library?project=123456789&token={TOKEN} and retry.'
        ),
        'status': 'PERMISSION_DENIED',
    }
}

#: A refused key, as the Gemini API answers one: a 400 whose detail names the reason API_KEY_INVALID.
REFUSED_KEY = {
    'error': {
        'code': 400,
        'message': f'API key not valid for key sk-{MASKED}. Please pass a valid API key.',
        'status': 'INVALID_ARGUMENT',
        'details': [{'@type': 'type.googleapis.com/google.rpc.ErrorInfo', 'reason': 'API_KEY_INVALID'}],
    }
}

#: A rate limit, as the Gemini API answers one, naming a URL with a token in its query.
RATE_LIMITED = {
    'error': {
        'code': 429,
        'message': (
            'Resource has been exhausted (e.g. check quota). Request more at '
            f'https://console.developers.google.com/iam-admin/quotas?project=123456789&token={TOKEN} and retry.'
        ),
        'status': 'RESOURCE_EXHAUSTED',
    }
}


def _shown(text):
    """The parts of the provider's key, URL or token that ``text`` still carries."""
    return [part for part in (MASKED, TOKEN, 'console.developers.google.com') if part in text]


def _traceback(error):
    """The whole traceback a renderer would print for ``error``, its chained errors included."""
    return ''.join(traceback.format_exception(type(error), error, error.__traceback__))


def _package(monkeypatch):
    """The node loaded as a package of its own; its name."""
    monkeypatch.setitem(sys.modules, 'depends', SimpleNamespace(depends=lambda *_: None))
    package = f'_accessibility_describe_errors_{uuid.uuid4().hex[:8]}'
    spec = importlib.util.spec_from_file_location(
        package, NODE_DIR / '__init__.py', submodule_search_locations=[str(NODE_DIR)]
    )
    monkeypatch.setitem(sys.modules, package, importlib.util.module_from_spec(spec))
    spec.loader.exec_module(sys.modules[package])
    return package


def _iglobal(package):
    """The node's IGlobal on a stand-in server that serves the key."""
    cls = importlib.import_module(f'{package}.IGlobal').IGlobal
    cls.server = StandInServer(
        {'google': {'credentialMode': 'apiKey', 'apikey': KEY}}, scopes={'google': {'model': '*'}}
    )
    glb = cls()
    glb.glb = SimpleNamespace(
        controlId='c1', id='describe_1', name='describe_1', logicalType='rocketride.accessibility_describe', physicalType='python',
        capabilities=0, connConfig={},
    )  # fmt: skip
    glb.IEndpoint = SimpleNamespace(endpoint=SimpleNamespace(bag={}))
    return glb


def _failed_call(monkeypatch, status, body):
    """The error the node raises when the API answers its request with ``status`` and ``body``; its module's warnings."""
    monkeypatch.delenv('GOOGLE_GENAI_HTTP_CLIENT', raising=False)

    def answer(request):
        return httpx.Response(status, headers={'content-type': 'application/json'}, content=json.dumps(body).encode())

    package = _package(monkeypatch)
    module = importlib.import_module(f'{package}.accessibility_vision')
    warned: list[str] = []
    monkeypatch.setattr(module, 'warning', lambda message, *a, **kw: warned.append(str(message)))
    # The node's own options, with the mock transport added to the client the SDK builds from them
    options = dict(gemini_http.HTTP_OPTIONS)
    options['client_args'] = {**options['client_args'], 'transport': httpx.MockTransport(answer)}
    monkeypatch.setattr(gemini_http, 'HTTP_OPTIONS', options)
    glb = _iglobal(package)

    glb.beginGlobal()
    try:
        question = Question()
        question.addContext('data:image/png;base64,AAAA')
        question.addQuestion('Describe the scene.')
        with pytest.raises(ExplainedError) as raised:
            glb.chat.chat(question, system_prompt='Describe the scene for a blind person.')
    finally:
        glb.endGlobal()
    return raised.value, warned


@pytest.mark.parametrize(
    'status, body, words, sentence',
    [
        (
            400,
            REFUSED_KEY,
            'API key not valid',
            "Authentication failed. Please check the Gemini API key of the node's Google connection.",
        ),
        (
            429,
            RATE_LIMITED,
            'Resource has been exhausted',
            'Rate limit exceeded. Please wait a moment before trying again.',
        ),
        (403, REFUSAL, 'Permission denied on project', 'Google AI error: the run log holds its message.'),
    ],
)
def test_a_failed_call_is_the_nodes_sentence_and_its_words_are_in_the_log_alone_sanitized(
    monkeypatch, status, body, words, sentence
):
    """A refused key, a rate limit and a 403 no sentence covers fail as the node words them; the log holds the rest."""
    error, warned = _failed_call(monkeypatch, status, body)

    assert (error.code, str(error)) == ('provider_error', sentence)
    assert [part for part in (words, '123456789') if part in str(error)] == [], str(error)
    assert _shown(str(error)) == [], str(error)
    # The provider's words are in the run log alone, sanitized: its sentence is there, the key, URL and token are not
    (logged,) = [line for line in warned if 'the call failed' in line]
    assert words in logged, logged
    assert _shown(logged) == [], logged


def test_a_provider_error_is_raised_unchained_so_no_traceback_shows_the_raw_one(monkeypatch):
    """The SDK's raw error is not the node error's cause or context: its traceback names no key, URL or token."""
    error, _ = _failed_call(monkeypatch, 403, REFUSAL)

    assert error.__cause__ is None and error.__suppress_context__ is True
    assert _shown(_traceback(error)) == [], _traceback(error)


def test_a_client_that_fails_to_build_is_named_sanitized_and_unchained(monkeypatch):
    """The SDK's words for a client it cannot build reach the start's error with no key, URL or token, in any traceback."""

    def refuse_to_build(**kwargs):
        """google-genai's Client refusing to build, its text naming a masked key and a URL with a token."""
        raise ValueError(
            f'Could not build a client for key sk-{MASKED}: see '
            f'https://console.developers.google.com/apis/credentials?token={TOKEN} for details.'
        )

    package = _package(monkeypatch)
    module = importlib.import_module(f'{package}.accessibility_vision')
    monkeypatch.setattr(module, 'genai', SimpleNamespace(Client=refuse_to_build))
    glb = _iglobal(package)

    with pytest.raises(ValueError) as raised:
        glb.beginGlobal()

    error = raised.value
    said = str(error)
    assert (
        said.startswith('Failed to initialize Google AI client (ValueError): ') and 'Could not build a client' in said
    ), said
    assert _shown(said) == [], said
    assert error.__cause__ is None and error.__suppress_context__ is True
    assert _shown(_traceback(error)) == [], _traceback(error)
