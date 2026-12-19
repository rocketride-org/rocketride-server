# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The Gemini Vision node shows a provider's error text only sanitized: no key, no URL, no token.

The node formats its own errors (``_format_user_error``): a known case gets a
fixed sentence, any other carries the SDK's text, which reaches the caller and
the log. That text can name a masked key and a URL with a token in its query,
so the node runs it through ``sanitize_provider_message`` first, and its
warnings do the same with whatever error reaches them. These tests fail the
node's request with a 403 built as google-genai builds it, and read the error
and its whole traceback, then the warnings of both lanes.
"""

import base64
import importlib
import importlib.util
import sys
import traceback
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from ai.common.schema import Doc, Question

errors = pytest.importorskip('google.genai.errors')

NODE_DIR = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'llm_vision_gemini'

#: The part of a key the provider echoes back; it must reach nothing the node shows.
MASKED = 'abc***xyz'

#: The token in the query of the URL the provider names; it must reach nothing the node shows.
TOKEN = 'tok3nVALUE9'

#: A 403 no fixed sentence covers, its message naming a masked key and a URL with a token in its query.
REFUSAL = {
    'error': {
        'code': 403,
        'message': (
            f'Project proj_Ab12Cd may not use this model with key AIza{MASKED}. See '
            f'https://generativelanguage.googleapis.com/v1beta/models?token={TOKEN} for details.'
        ),
        'status': 'PERMISSION_DENIED',
    }
}


def _shown(text):
    """The parts of the provider's key, URL or token that ``text`` still carries."""
    return [part for part in (MASKED, TOKEN, 'generativelanguage.googleapis.com') if part in text]


def _package(monkeypatch):
    """The node loaded as a package of its own; its name."""
    monkeypatch.setitem(sys.modules, 'depends', SimpleNamespace(depends=lambda *_: None))
    package = f'_vision_gemini_errors_{uuid.uuid4().hex[:8]}'
    spec = importlib.util.spec_from_file_location(
        package, NODE_DIR / '__init__.py', submodule_search_locations=[str(NODE_DIR)]
    )
    monkeypatch.setitem(sys.modules, package, importlib.util.module_from_spec(spec))
    spec.loader.exec_module(sys.modules[package])
    return package


def _traceback(error):
    """The whole traceback a renderer would print for ``error``, its chained errors included."""
    return ''.join(traceback.format_exception(type(error), error, error.__traceback__))


def _sdk_error():
    """The error google-genai raises for the 403 answer."""
    return errors.ClientError(403, REFUSAL)


def _refused_call(monkeypatch):
    """The error the node's chat raises when the API answers its request with the 403."""
    from rocketlib.process import ProcessApi

    module = importlib.import_module(f'{_package(monkeypatch)}.gemini_vision')

    def refuse(**_):
        """The request, answered with the 403."""
        raise _sdk_error()

    class Client:
        """A google-genai client whose request is answered with the 403."""

        aio = None
        models = SimpleNamespace(generate_content=refuse)

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

    monkeypatch.setattr(module, 'close_async_client', lambda aio: None)
    chat = module.Chat.__new__(module.Chat)
    chat._process = ProcessApi()
    chat._genai_client = Client

    question = Question()
    question.addContext('data:image/png;base64,' + base64.b64encode(b'image').decode('ascii'))
    question.addQuestion('What is in this image?')
    call = SimpleNamespace(settings={}, model='models/gemini-2.5-flash', output_tokens=64)
    with chat.calling(call):
        with pytest.raises(Exception) as raised:
            chat.chat(question)
    return raised.value


def test_a_provider_error_reaches_the_caller_sanitized(monkeypatch):
    """The 403's own words reach the error, with no masked key, URL or token in them."""
    said = str(_refused_call(monkeypatch))

    # The fallback sentence, carrying the provider's own words: no fixed sentence took this one
    assert said.startswith('Google AI error: ') and 'may not use this model' in said, said
    assert _shown(said) == [], said


def test_a_provider_error_is_raised_unchained_so_no_traceback_shows_the_raw_one(monkeypatch):
    """The SDK's raw error is not the node error's cause or context: its traceback names no key, URL or token."""
    error = _refused_call(monkeypatch)

    assert error.__cause__ is None and error.__suppress_context__ is True
    assert _shown(_traceback(error)) == [], _traceback(error)


def _failing_node(monkeypatch, warned, **instance):
    """A node whose question fails with the SDK's error, its warnings collected in ``warned``; and its module."""
    module = importlib.import_module(f'{_package(monkeypatch)}.IInstance')
    monkeypatch.setattr(module, 'warning', lambda message, *a, **kw: warned.append(str(message)))

    def fail(question):
        """The node's question failing with the SDK's error."""
        raise _sdk_error()

    node_class = type(
        'Node',
        (module.IInstance,),
        {'settings': SimpleNamespace(prompt='What is in this image?'), 'preventDefault': lambda self: None},
    )
    node = node_class.__new__(node_class)
    node.instance = SimpleNamespace(**instance)
    node._question = fail
    return module, node


def test_a_warning_shows_the_error_sanitized(monkeypatch):
    """A failed document's warning carries the error's words, with no masked key, URL or token in them."""
    warned: list[str] = []
    written = []
    _, node = _failing_node(monkeypatch, warned, writeDocuments=written.append)

    node.writeDocuments([Doc(type='Image', page_content='AAAA')])

    assert written == [], 'a failed document wrote an answer'
    assert len(warned) == 1 and 'may not use this model' in warned[0], warned
    assert _shown(warned[0]) == [], warned[0]


def test_an_image_lane_warning_shows_the_error_sanitized(monkeypatch):
    """A failed frame on the image lane warns with the error's words, with no masked key, URL or token in them."""
    warned: list[str] = []
    written = []
    module, node = _failing_node(monkeypatch, warned, writeText=written.append)

    # One whole frame: its begin, its bytes, its end, where the node asks its question
    node.writeImage(module.AVI_ACTION.BEGIN, 'image/png', b'')
    node.writeImage(module.AVI_ACTION.WRITE, 'image/png', b'\x89PNG')
    node.writeImage(module.AVI_ACTION.END, 'image/png', b'')

    assert written == [], 'a failed frame wrote an answer'
    assert len(warned) == 1 and 'may not use this model' in warned[0], warned
    assert _shown(warned[0]) == [], warned[0]
