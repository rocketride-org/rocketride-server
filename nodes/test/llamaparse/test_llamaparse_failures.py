# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
A parse that failed is a failed object: the LlamaParse node writes nothing for it and names the failure.

LlamaParse unreachable, an HTTP error, the node's wait running out, or a call
that ends with no documents (the pinned SDK's ``ignore_errors``, on by
default, turns any failed request into an empty list) each fail the object
through its completion code, and no lane receives anything for it: neither
the parse's text nor the note the node writes for a document with no text. No
page is booked for a failed parse. A parse that succeeded and found no text
(a blank document) still writes that note, and a normal parse is unchanged.

The LlamaParse client is a stand-in that never opens a connection: each load
plays one scripted step (a result, or an error the real SDK raises).
"""

from __future__ import annotations

import asyncio
import base64
import copy
import importlib
import sys
import threading
from types import ModuleType, SimpleNamespace
from typing import Any, Callable, List

import httpx
import pytest
from rocketlib.process import ProcessApi

#: The host a stand-in error names; it must never reach a completion code.
_HOST = 'api.cloud.llamaindex.ai'

#: A document's bytes, as the tags stream gathers them.
_PDF = b'%PDF-1.7 a'


# =============================================================================
# Stand-ins
# =============================================================================


class _ScriptedLlamaParse:
    """
    Stands in for ``LlamaParse``: each ``load_data`` plays the next scripted step, and no request leaves.

    The request's copy (``parser.request_client``) is a shallow copy, so the
    script and the record of loads are shared with the cached client.
    """

    def __init__(self, steps: List[Callable[[], Any]]) -> None:
        """
        Keep the steps the loads play, in order, and the SDK's adjustable fields.

        Args:
            steps: One callable per load: it returns the load's documents or raises the load's error.
        """
        # The fields a request may change on its copy, at the SDK's defaults
        self.max_timeout = 2000
        self.job_timeout_in_seconds = None
        self.max_pages = None
        self.custom_client = None

        # The script and the count of loads run, shared with every request's copy
        self.steps = list(steps)
        self.loads: List[int] = []

    def load_data(self, file_data: bytes, extra_info: Any = None) -> Any:
        """
        Play the next step; past the script, the last step again.

        Args:
            file_data: The document's bytes.
            extra_info: The file name the node passes.

        Returns:
            What the step returns.
        """
        # Count the load, then play the step it reached
        self.loads.append(len(self.loads))
        step = self.steps.pop(0) if len(self.steps) > 1 else self.steps[0]
        return step()


def _documents(*texts: str) -> Callable[[], Any]:
    """A step that answers with one parsed document per text, as the SDK's ``Document``s."""
    return lambda: [SimpleNamespace(text=text, metadata={}) for text in texts]


def _raises(error: BaseException) -> Callable[[], Any]:
    """A step that raises ``error``, as the SDK raises with ``ignore_errors`` off."""

    def step() -> Any:
        """Raise the scripted error, as the SDK's load raises it."""
        raise error

    return step


def _hangs() -> Any:
    """A step that waits on the worker's event loop until the node stops the parse (it cancels the loop's tasks)."""
    return asyncio.get_event_loop().run_until_complete(asyncio.sleep(60))


def _http_500() -> httpx.HTTPStatusError:
    """LlamaParse's 500, as httpx raises it for the SDK; built locally, nothing is sent."""
    request = httpx.Request('POST', f'https://{_HOST}/api/parsing/upload')
    response = httpx.Response(500, request=request, json={'detail': 'Internal Server Error'})
    return httpx.HTTPStatusError('Server error 500 Internal Server Error', request=request, response=response)


#: The node's wait for a parse that ends by itself: a catcher for a hang, never a measure of speed
_HANG_GUARD_SECONDS = 300

#: Each way a parse fails, by name: the steps every load of it plays.
_FAILURES = {
    # The host cannot be reached, raised by the SDK (``ignore_errors`` off)
    'unreachable': [_raises(httpx.ConnectError(f'[Errno 11001] getaddrinfo failed for {_HOST}'))],
    # LlamaParse answers 500, raised by the SDK
    'http 500': [_raises(_http_500())],
    # The SDK swallowed the failed request (``ignore_errors``, its default) and its retry: no documents
    'no documents': [_documents(), _documents()],
    # The worker ended with neither a result nor an error to hand back
    'no result': [_raises(RuntimeError('Event loop is closed'))],
    # The parse outlasts the node's wait
    'timeout': [_hangs],
}


class _Lanes:
    """The instance's output lanes: the listened ones, and everything written to any lane."""

    def __init__(self, listened: set) -> None:
        """
        Start with nothing written.

        Args:
            listened: The lanes a node downstream listens to.
        """
        self.listened = listened
        self.written: List[Any] = []

    def hasListener(self, lane):  # noqa: N802 (engine method name)
        """Whether ``lane`` is listened to."""
        return lane in self.listened

    def writeText(self, text):  # noqa: N802 (engine method name)
        """Record a text written downstream."""
        self.written.append(('text', text))

    def writeTable(self, table):  # noqa: N802 (engine method name)
        """Record a table written downstream."""
        self.written.append(('table', table))

    def writeDocuments(self, documents):  # noqa: N802 (engine method name)
        """Record documents written downstream."""
        self.written.append(('documents', documents))


class _Doc:
    """A document on the documents lane: its type and base64 content, copied as ``Doc.model_copy`` copies."""

    def __init__(self, page_content: str) -> None:
        """Hold a ``Document`` with ``page_content``."""
        self.type = 'Document'
        self.page_content = page_content

    def model_copy(self) -> '_Doc':
        """A copy of its own."""
        return copy.copy(self)


@pytest.fixture
def parser_module(monkeypatch):
    """The node's parser module, imported afresh with ``depends`` a no-op and its page events recorded."""
    # Step 1: nothing is installed, and the node is imported fresh
    depends = ModuleType('depends')
    depends.depends = lambda *args, **kwargs: None
    monkeypatch.setitem(sys.modules, 'depends', depends)
    for name in ('nodes.llamaparse.parser', 'nodes.llamaparse.options'):
        monkeypatch.delitem(sys.modules, name, raising=False)
    module = importlib.import_module('nodes.llamaparse.parser')

    # Step 2: every page event the parse books lands in a list of the test's
    events: List[dict] = []
    monkeypatch.setattr(module, 'metrics', SimpleNamespace(event=events.append))
    module.booked = events

    # Step 3: the node's wait is a hang guard: these parses are scripted and end by themselves, so a short wait
    # would measure only the machine. The one parse that never ends shortens it (``_hung``)
    monkeypatch.setattr(module, 'PARSE_WAIT_SECONDS', _HANG_GUARD_SECONDS)
    monkeypatch.setattr(module, 'STOP_GRACE_SECONDS', 5)
    return module


def _hung(module, monkeypatch, failure: str = 'timeout') -> None:
    """For the parse that hangs for ever, the node waits 0.3 seconds: only that wait ends it, on any machine."""
    if failure == 'timeout':
        monkeypatch.setattr(module, 'PARSE_WAIT_SECONDS', 0.3)


def _parser(module, steps: List[Callable[[], Any]]):
    """A parser over a scripted client, built as the IGlobal builds it."""
    return module.Parser('llamaparse', {}, _ScriptedLlamaParse(steps), ProcessApi())


def _run(module, steps: List[Callable[[], Any]], path: str, monkeypatch):
    """
    One document through the instance by ``path``; return the completion codes and what the lanes received.

    Args:
        module: The parser module.
        steps: The scripted client's steps.
        path: ``tag lane`` (the tags stream's end), ``close`` (bytes left at the object's close) or
            ``documents`` (the documents lane).
        monkeypatch: The test's monkeypatch.

    Returns:
        ``(codes, written)``.
    """
    # Step 1: an instance on the scripted parser, the lanes a node downstream listens to recorded
    instance_module = importlib.import_module('nodes.llamaparse.IInstance')
    codes: List[str] = []
    instance = instance_module.IInstance()
    instance.IGlobal = SimpleNamespace(_parserLock=threading.Lock())
    instance._call_parser = _parser(module, steps)
    listened = {'documents', 'text'} if path == 'documents' else {'text', 'table'}
    instance.instance = _Lanes(listened)
    monkeypatch.setattr(instance, 'preventDefault', lambda: None, raising=False)
    instance.open(SimpleNamespace(fileName='a.pdf', size=10, objectFailed=False, completionCode=codes.append))

    # Step 2: the document reaches the node by the path under test
    if path == 'tag lane':
        instance._process_document(document_data=_PDF, mime_type='application/pdf')
    elif path == 'close':
        instance._document_data = _PDF
        instance.close()
    else:
        instance.writeDocuments([_Doc(base64.b64encode(_PDF).decode())])
    return codes, instance.instance.written


# =============================================================================
# A failed parse fails the object and writes nothing
# =============================================================================


@pytest.mark.parametrize('path', ['tag lane', 'close', 'documents'])
@pytest.mark.parametrize('failure', list(_FAILURES))
def test_a_failed_parse_fails_the_object_and_writes_nothing(parser_module, monkeypatch, failure, path):
    """Each failure, by each path into the node, fails the object once with no host named, no lane written, no page booked."""
    _hung(parser_module, monkeypatch, failure)
    codes, written = _run(parser_module, _FAILURES[failure], path, monkeypatch)

    # One completion code, the node's fixed sentence; the provider's host never in it
    assert written == []
    assert len(codes) == 1
    assert codes[0].startswith('LlamaParse: the document could not be parsed')
    assert _HOST not in codes[0]
    # LlamaParse charged nothing the node could count, so no page is booked
    assert parser_module.booked == []


@pytest.mark.parametrize('failure', list(_FAILURES))
def test_a_failed_parse_raises_from_the_parser_and_is_never_a_result(parser_module, monkeypatch, failure):
    """The parser raises for each failure, never as a key refusal, and books no page."""
    _hung(parser_module, monkeypatch, failure)
    parser = _parser(parser_module, _FAILURES[failure])

    with pytest.raises(Exception) as failed:
        parser.parse(_PDF, 'a.pdf')

    # A refusal names the key; these are failures of another kind
    assert not isinstance(failed.value, parser_module.LlamaParseRefused)
    assert parser_module.booked == []


def test_a_later_documents_call_on_a_failed_object_parses_and_writes_nothing(parser_module, monkeypatch):
    """After a parse failed the object, a later documents call on it loads nothing, writes nothing and forwards nothing."""
    # Step 1: an object whose completion code marks it failed, as the engine's entry does
    codes: List[str] = []
    entry = SimpleNamespace(fileName='a.pdf', size=10, objectFailed=False)

    def fail(code: str) -> None:
        """Record the completion code and mark the object failed."""
        codes.append(code)
        entry.objectFailed = True

    entry.completionCode = fail

    # Step 2: an instance whose first load fails and whose next load would find text
    instance_module = importlib.import_module('nodes.llamaparse.IInstance')
    instance = instance_module.IInstance()
    instance.IGlobal = SimpleNamespace(_parserLock=threading.Lock())
    client = _ScriptedLlamaParse([_raises(_http_500()), _documents('late text')])
    instance._call_parser = parser_module.Parser('llamaparse', {}, client, ProcessApi())
    instance.instance = _Lanes({'documents', 'text'})
    prevented: List[bool] = []
    monkeypatch.setattr(instance, 'preventDefault', lambda: prevented.append(True) or 'prevented', raising=False)
    instance.open(entry)

    # Step 3: two documents calls on the one object; the first fails it
    document = _Doc(base64.b64encode(_PDF).decode())
    instance.writeDocuments([document])
    result = instance.writeDocuments([document])

    # The second call loaded nothing, wrote nothing and still kept the originals from passing through
    assert len(codes) == 1
    assert len(client.loads) == 1
    assert instance.instance.written == []
    assert result == 'prevented' and prevented == [True, True]


@pytest.mark.parametrize(
    ('failure', 'said'),
    [
        ('timeout', 'LlamaParse did not finish the parse within 0.3 seconds'),
        ('no documents', 'LlamaParse returned no document'),
        ('no result', 'the parse ended without a result'),
    ],
)
def test_a_failure_the_node_detects_is_named_in_the_completion_code(parser_module, monkeypatch, failure, said):
    """A timeout, an empty answer or a missing result is named in the object's completion code."""
    _hung(parser_module, monkeypatch, failure)
    codes, _ = _run(parser_module, _FAILURES[failure], 'tag lane', monkeypatch)

    assert len(codes) == 1
    assert codes[0].startswith('LlamaParse: the document could not be parsed: ') and said in codes[0]


def test_a_timed_out_parse_is_stopped_before_the_object_fails(parser_module, monkeypatch):
    """The node stops the hung worker (its loop's tasks cancelled) and then fails the object."""
    _hung(parser_module, monkeypatch)
    process = ProcessApi()
    threads: List[threading.Thread] = []
    started = process.thread
    monkeypatch.setattr(process, 'thread', lambda fn, **kw: threads.append(started(fn, **kw)) or threads[-1])
    parser = parser_module.Parser('llamaparse', {}, _ScriptedLlamaParse([_hangs]), process)

    with pytest.raises(Exception):
        parser.parse(_PDF, 'a.pdf')

    (worker,) = threads
    assert not worker.is_alive()
    assert parser._abandoned == []


# =============================================================================
# A parse that succeeded is written, a blank document with the note
# =============================================================================


@pytest.mark.parametrize('path', ['tag lane', 'close'])
def test_a_normal_parse_writes_its_text(parser_module, monkeypatch, path):
    """A parse that found text writes it to the text lane, fails nothing and books its page."""
    codes, written = _run(parser_module, [_documents('Revenue grew.')], path, monkeypatch)

    assert codes == []
    assert written == [('text', 'Revenue grew.')]
    assert [event['llamaparse_pages'] for event in parser_module.booked] == [1]


def test_a_blank_document_that_parsed_writes_the_note_that_no_text_was_found(parser_module, monkeypatch):
    """A blank document that parsed writes the no-text note, fails nothing and books its page."""
    codes, written = _run(parser_module, [_documents('')], 'tag lane', monkeypatch)

    assert codes == []
    ((lane, text),) = written
    assert lane == 'text' and text.startswith('# Document Processing Result')
    assert 'no text content was extracted' in text
    # The parse succeeded, so LlamaParse's page is booked
    assert [event['llamaparse_pages'] for event in parser_module.booked] == [1]


def test_a_blank_document_is_a_result_with_its_page_never_an_error(parser_module):
    """The parser's result for a blank document: empty text and the page it counted, no error in its metadata."""
    result = _parser(parser_module, [_documents('')]).parse(_PDF, 'a.pdf')

    assert result['text'] == '' and result['page_count'] == 1
    assert 'error' not in result['parsing_metadata']


def test_a_parse_retried_after_no_documents_that_then_succeeds_is_a_success(parser_module, monkeypatch):
    """A first load with no documents and a retry that finds text writes that text and fails nothing."""
    codes, written = _run(parser_module, [_documents(), _documents('found on retry')], 'tag lane', monkeypatch)

    assert codes == []
    assert written == [('text', 'found on retry')]
