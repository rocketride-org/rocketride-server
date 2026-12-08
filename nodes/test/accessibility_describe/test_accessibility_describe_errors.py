# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The Accessibility Describe node shows a provider's error text only sanitized: no key, no URL, no token.

The node formats its own errors (``_format_user_error``): a known case gets a
fixed sentence, any other carries the provider's text, which reaches the
caller and the log. That text can name a masked key and a URL with a token in
its query, so the node runs it through ``sanitize_provider_message`` first.
This test answers the node's real request with a 403 that google-genai raises
as it does for the API, and reads the error.
"""

import importlib
import importlib.util
import json
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from ai.common.schema import Question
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


def test_a_provider_error_reaches_the_caller_sanitized(monkeypatch):
    """The 403's own words reach the error, with no masked key, URL or token in them."""
    monkeypatch.delenv('GOOGLE_GENAI_HTTP_CLIENT', raising=False)

    def refuse(request):
        return httpx.Response(403, headers={'content-type': 'application/json'}, content=json.dumps(REFUSAL).encode())

    monkeypatch.setitem(sys.modules, 'depends', SimpleNamespace(depends=lambda *_: None))
    package = f'_accessibility_describe_errors_{uuid.uuid4().hex[:8]}'
    spec = importlib.util.spec_from_file_location(
        package, NODE_DIR / '__init__.py', submodule_search_locations=[str(NODE_DIR)]
    )
    monkeypatch.setitem(sys.modules, package, importlib.util.module_from_spec(spec))
    spec.loader.exec_module(sys.modules[package])
    module = importlib.import_module(f'{package}.accessibility_vision')
    # The node's own options, with the mock transport added to the client the SDK builds from them
    options = dict(module.HTTP_OPTIONS)
    options['client_args'] = {**options['client_args'], 'transport': httpx.MockTransport(refuse)}
    monkeypatch.setattr(module, 'HTTP_OPTIONS', options)
    cls = importlib.import_module(f'{package}.IGlobal').IGlobal
    cls.server = StandInServer({'gemini': {'apikey': KEY}})
    glb = cls()
    glb.glb = SimpleNamespace(
        controlId='c1', id='describe_1', name='describe_1', logicalType='accessibility_describe', physicalType='python',
        capabilities=0, connConfig={},
    )  # fmt: skip
    glb.IEndpoint = SimpleNamespace(endpoint=SimpleNamespace(bag={}))

    glb.beginGlobal()
    try:
        question = Question()
        question.addContext('data:image/png;base64,AAAA')
        question.addQuestion('Describe the scene.')
        with pytest.raises(module.AccessibilityVisionError) as raised:
            glb.chat.chat(question, system_prompt='Describe the scene for a blind person.')
    finally:
        glb.endGlobal()

    said = str(raised.value)
    # The fallback sentence, carrying the provider's own words: no fixed sentence took this one
    assert said.startswith('Google AI error: ') and 'Permission denied on project' in said, said
    shown = [part for part in (MASKED, TOKEN, 'console.developers.google.com') if part in said]
    assert shown == [], said
