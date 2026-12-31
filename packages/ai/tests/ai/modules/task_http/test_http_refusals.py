"""
What ``/webhook`` and ``/task/data`` answer, and what they read a body as.

Every request here is a real HTTP request to the real handler (``task_Data``)
over ASGI. Only the sign-in and the pipeline behind it are stand-ins (``_Pipeline``): it
refuses or fails where a test says so, and otherwise routes each object with
the data connection's own lane rules and text decoder, so a test sees which
lane an object reaches and what it reads there.

- R02-C01-03-b1: a refused call answers 400, not 200
- R02-C09-03-b2: a key in the URL of ``/task`` is ignored
- R03-C08-04-b1: a form part without a filename keeps its type
- R03-C08-04-b2: a compressed body is unpacked or refused
- a JSON or question body reaches its lane as one value, whatever its size
"""

import asyncio
import bz2
import dataclasses
import gzip
import json
import random
import threading
import tracemalloc
import zlib
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI, Request

from ai.modules.data.data_conn import DataConn, declared_charset, text_decoder
from ai.modules.task.store_gate import require_account_key
from ai.modules.task.task_control import Listing
from ai.modules.task.types import TaskError
from ai.modules.task_http import body as body_mod
from ai.modules.task_http import task_data as task_data_mod
from starlette.datastructures import Headers
from starlette.formparsers import MultiPartParser, MultipartPart
from starlette.requests import ClientDisconnect

from rocketlib import IJson
from rocketride.core.exceptions import PipeException

TEXT = ('Content-Type', 'text/plain')
GZIP = ('Content-Encoding', 'gzip')
ACCOUNT = SimpleNamespace(auth='rr_x', endpoints=None)

#: Every code a refused open answers 400 with, as the contract lists them.
REFUSAL_CODES = [
    'TASK_NOT_REGISTERED',
    'TASK_PERMISSION_DENIED',
    'TASK_INVALID_ARGUMENT',
    'TASK_SOURCE_REQUIRED',
    'TASK_AUTH_REQUIRED',
    'SUBSCRIPTION_REQUIRED',
    'OUT_OF_CREDITS',
    'TASK_ENGINE_UNAVAILABLE',
    'TASK_ENGINE_START_FAILED',
    'TASK_STOPPED',
    'TASK_COMPLETED',
]


def _refused(code, message='refused by the server'):
    """The error the SDK raises for a refusal the server answered with ``code`` (None: without one)."""
    return PipeException({'message': message, 'success': False, **({'code': code} if code else {})})


class _Pipe:
    """One object's pipe: opened, written, then closed or cancelled."""

    def __init__(self, pipeline, meta, mime_type, fail):
        """``fail`` is ``(step, error)``: the step that raises it, or None."""
        self.pipe_id = len(pipeline.objects) + 1
        self.pipeline = pipeline
        self.meta = meta
        self.mime_type = mime_type
        self.fail = fail or (None, None)
        self.data = b''
        self.writes = []
        self.values = []
        self.parts = []
        self.held = b''
        self.closed = self.cancelled = False
        self.lane = None

    def _step(self, name):
        """Raise when this is the step the test makes fail."""
        if self.fail[0] == name:
            raise self.fail[1]

    async def __aenter__(self):
        """Open: the object exists for the pipeline only once this succeeded."""
        self._step('open')
        listeners = SimpleNamespace(getListeners=lambda: self.pipeline.reads)
        self.lane = DataConn._determine_lane(None, self.mime_type, listeners)
        self.pipeline.objects.append(self)
        return self

    async def __aexit__(self, *_):
        """Close on the way out when the block did not, as the SDK does: an error of this close hides the block's."""
        if not self.closed:
            self.closed = True
            if self.cancelled:
                raise PipeException(
                    {'message': f'Pipe {self.pipe_id}: the request was cancelled', 'code': 'TASK_CANCELLED'}
                )

    async def write(self, chunk):
        """Take a piece of the object."""
        self._step('write')
        if not isinstance(chunk, bytes):
            raise ValueError('Buffer must be bytes')
        self.writes.append(len(chunk))
        if self.lane in ('json', 'questions') and self.pipeline.keep:
            # These lanes take one value per write (DataConn._write_sync)
            value = json.loads(chunk.decode('utf-8'))
            self.values.append(IJson(value) if self.lane == 'json' else value)
        if self.pipeline.keep:
            self.data += chunk
        await asyncio.sleep(0)

    async def _write_part(self, chunk, last):
        """Take one piece of a streamed write: kept for a lane of values, passed on to any other (DataConn)."""
        self.parts.append((len(chunk), last))
        if self.lane in ('json', 'questions'):
            self.held += chunk
            chunk, self.held = (self.held, b'') if last else (b'', self.held)
        if chunk:
            await self.write(chunk)

    async def cancel(self):
        """Give the object up: nothing the pipeline holds of it is processed."""
        self.cancelled = True

    async def close(self):
        """Process the object: what the lane's reader received, or nothing when no component reads it."""
        self._step('close')
        assert not self.parts or self.parts[-1][1], 'a streamed write that never ended fails the close'
        self.closed = True
        return {} if self.read is None else {self.lane: [self.read]}

    @property
    def read(self):
        """What the component on the object's lane read; None when nothing reads that lane."""
        reader = 'tags' if self.lane == 'raw' else self.lane
        if reader not in self.pipeline.reads:
            return None
        if self.lane == 'text':
            return text_decoder(declared_charset(self.mime_type) or 'utf-8').decode(self.data, True)
        return self.data.decode('latin-1')


class _Pipeline:
    """The pipeline and the loopback client in front of it."""

    def __init__(self, *reads, fails=(), keep=True):
        """
        Say which lanes the pipeline reads and what fails.

        Args:
            reads: The lanes with a reader (``tags`` is a reader of files).
            fails: One ``(step, error)`` or None per object, in order.
            keep: Keep the bytes written; off to watch memory.
        """
        self.reads = list(reads) or ['text']
        self.fails = list(fails)
        self.keep = keep
        self.objects = []
        self.connected = 0

    def client(self, *_args, **_kwargs):
        """The client ``task_Data`` builds."""
        return self

    async def connect(self):
        """Count the connections opened."""
        self.connected += 1

    async def disconnect(self):
        """Nothing to release."""

    def debug_message(self, message):
        """Drop the log line."""

    async def pipe(self, token, meta, mime_type, params=None):
        """A pipe for one object."""
        return _Pipe(self, meta, mime_type, self.fails.pop(0) if self.fails else None)


@pytest.fixture
def send(monkeypatch):
    """``send(pipeline, headers, body, path=...)``: one real POST; returns ``(status, answer)``."""

    def post(pipeline, headers=(TEXT,), body=b'hello', path='/webhook/acme.docs.webhook_1'):
        monkeypatch.setattr(task_data_mod, 'InProcessClient', pipeline.client)
        app = FastAPI()
        app.state.task = SimpleNamespace()
        for route in ('/webhook/{address:path}', '/task/data/{address:path}'):
            app.add_api_route(route, task_data_mod.task_Data, methods=['POST'])

        async def signed_in(scope, receive, deliver):
            """The account the server's sign-in leaves on the request."""
            if scope['type'] == 'http':
                scope.setdefault('state', {})['account'] = ACCOUNT
            await app(scope, receive, deliver)

        async def go():
            transport = httpx.ASGITransport(app=signed_in)
            async with httpx.AsyncClient(transport=transport, base_url='http://engine') as http:
                return await http.post(path, headers=list(headers), content=body)

        answer = asyncio.run(asyncio.wait_for(go(), 60))
        post.headers = answer.headers
        return answer.status_code, answer.json()

    return post


def _form(*parts):
    """``(headers, body)`` of a form; a part is ``(name, content type or None, filename or None, bytes)``."""
    body = b''
    for name, content_type, filename, content in parts:
        named = f'; filename="{filename}"' if filename else ''
        typed = f'Content-Type: {content_type}\r\n' if content_type is not None else ''
        body += f'--BB\r\nContent-Disposition: form-data; name="{name}"{named}\r\n{typed}\r\n'.encode('latin-1')
        body += content + b'\r\n'
    return [('Content-Type', 'multipart/form-data; boundary=BB')], body + b'--BB--\r\n'


# ---------------------------------------------------------------------------
# R02-C01-03-b1: a refused call answers 400
# ---------------------------------------------------------------------------


@pytest.mark.parametrize('path', ['/webhook/acme.docs.webhook_1', '/task/data/acme.docs.webhook_1'])
@pytest.mark.parametrize('code', REFUSAL_CODES)
def test_a_refused_open_answers_400_with_the_servers_message_and_code(send, path, code):
    """Every refusal at the open is an error for the caller, on both endpoints; the per-object block stays."""
    pipeline = _Pipeline(fails=[('open', _refused(code, 'the reason'))])
    status, answer = send(pipeline, path=path)
    assert (status, answer['status']) == (400, 'Error')
    assert (answer['error']['message'], answer['error']['code']) == ('the reason', code)
    assert answer['data']['objects']['body']['error'] == answer['error']
    assert answer['data']['objectsCompleted'] == 0 and pipeline.objects == []


def test_the_list_of_refusals_is_the_contracts():
    """No code is added to, or lost from, the list without this test saying so."""
    assert task_data_mod.OPEN_REFUSED_CODES == set(REFUSAL_CODES)


@pytest.mark.parametrize('code', ['TASK_PARAM_REJECTED', 'TASK_CANCELLED', None])
def test_an_open_that_fails_otherwise_stays_the_objects_failure(send, code):
    """A refused parameter value is described in the docs as a 200 with the error on the object."""
    status, answer = send(_Pipeline(fails=[('open', _refused(code))]))
    assert (status, answer['status']) == (200, 'OK')
    assert answer['data']['objects']['body']['error'].get('code') == code


@pytest.mark.parametrize('step', ['write', 'close'])
@pytest.mark.parametrize('code', [*REFUSAL_CODES, None])
def test_a_failure_after_the_open_never_answers_400(send, step, code):
    """A 400 with a code says nothing ran, so the same code after the open is the object's own failure."""
    pipeline = _Pipeline(fails=[(step, _refused(code))])
    status, answer = send(pipeline)
    assert (status, answer['status']) == (200, 'OK')
    assert len(pipeline.objects) == 1
    assert answer['data']['objects']['body']['error'].get('code') == code


def test_a_form_with_every_part_refused_answers_400_with_the_first_parts_error(send):
    """Nothing of the form ran: the form is refused, for the reason of its first part."""
    fails = [('open', _refused('TASK_NOT_REGISTERED', 'one')), ('open', _refused('OUT_OF_CREDITS', 'two'))]
    headers, body = _form(('a', None, None, b'1'), ('b', None, 'b.txt', b'2'))
    status, answer = send(_Pipeline(fails=fails), headers, body)
    assert (status, answer['error']['message'], answer['error']['code']) == (400, 'one', 'TASK_NOT_REGISTERED')
    assert list(answer['data']['objects']) == ['a', 'b']


@pytest.mark.parametrize(
    'other',
    [None, ('write', _refused('TASK_STOPPED')), ('close', _refused(None)), ('open', _refused('TASK_PARAM_REJECTED'))],
    ids=['ran', 'failed-after-the-open', 'failed-in-the-pipeline', 'parameter-refused'],
)
@pytest.mark.parametrize('first', [True, False])
def test_a_form_with_one_part_not_refused_answers_200(send, other, first):
    """A part that may have run must not be sent again, so the form is not refused as a whole."""
    refused = ('open', _refused('TASK_NOT_REGISTERED'))
    fails = [refused, other] if first else [other, refused]
    headers, body = _form(('a', None, None, b'1'), ('b', None, None, b'2'))
    status, answer = send(_Pipeline(fails=fails), headers, body)
    assert (status, answer['status']) == (200, 'OK')
    assert len(answer['data']['objects']) == 2


def test_an_empty_form_answers_200(send):
    """No part, so no refusal."""
    status, answer = send(_Pipeline(), [('Content-Type', 'multipart/form-data; boundary=BB')], b'--BB--\r\n')
    assert (status, answer['data']['objectsRequested']) == (200, 0)


def test_a_call_that_runs_answers_as_before(send):
    """The answer of a call that works keeps its shape."""
    status, answer = send(_Pipeline())
    assert status == 200
    assert answer == {
        'status': 'OK',
        'data': {
            'objectsRequested': 1,
            'objectsCompleted': 1,
            'resultTypes': {},
            'objects': {'body': {'text': ['hello'], 'status': 'OK'}},
        },
    }


@pytest.mark.parametrize(
    ('path', 'code'),
    [
        ('/webhook/acme', 'TASK_INVALID_ARGUMENT'),
        ('/webhook/acme.docs.webhook_1?teamId=x', 'TASK_INVALID_ARGUMENT'),
    ],
)
def test_what_the_endpoint_refuses_itself_stays_400_and_tells_its_code(send, path, code):
    """The refusals that answered 400 before do so still, with the code a client can read."""
    pipeline = _Pipeline()
    status, answer = send(pipeline, path=path)
    assert (status, answer['status'], answer['error']['code']) == (400, 'Error', code)
    assert pipeline.connected == 0


def test_a_broken_form_stays_400_without_a_code(send):
    """A form Starlette cannot read is refused as before."""
    status, answer = send(_Pipeline(), [('Content-Type', 'multipart/form-data; boundary=BB')], b'--XX nonsense')
    assert status == 400 and 'code' not in answer['error']


def test_the_refusal_of_a_scoped_key_on_a_paid_pipeline_has_its_code():
    """It had none, so it alone of the access refusals would have stayed a 200."""
    paid = Listing(mode='subscription')
    with pytest.raises(PermissionError, match='call it with your account key') as refused:
        require_account_key(paid, ['acme.docs.*'], 'acme.docs.webhook_1')
    assert refused.value.code == 'TASK_PERMISSION_DENIED' and refused.value.required == 'account key'


# ---------------------------------------------------------------------------
# R02-C09-03-b2: a key in the URL of /task
# ---------------------------------------------------------------------------


def test_a_key_in_the_url_of_task_is_never_a_credential():
    """Alone it is no sign-in; beside a key in the header it is ignored, as any other unknown name is."""
    from ai.web.auth_cache import AuthCache
    from ai.web.server import WebServer

    server = WebServer.__new__(WebServer)
    server._authenticators = []
    server.auth_cache = AuthCache()
    server.account = SimpleNamespace(
        authenticate=AsyncMock(side_effect=lambda key: ACCOUNT if key == 'rr_header' else (401, 'Invalid API key'))
    )

    def sign_in(*headers):
        """The refusal, or None and the account on the request."""
        scope = {'type': 'http', 'method': 'POST', 'path': '/task', 'query_string': b'auth=rr_url', 'headers': headers}
        request = Request({**scope, 'app': SimpleNamespace(state=SimpleNamespace(server=server))})
        return asyncio.run(server.authenticate_request(request)), request

    refusal, _ = sign_in()
    assert refusal.status_code == 401
    refusal, request = sign_in((b'authorization', b'Bearer rr_header'))
    assert refusal is None and request.state.account is ACCOUNT
    assert 'rr_url' not in str(server.account.authenticate.await_args_list)


# ---------------------------------------------------------------------------
# R03-C08-04-b1: the type of a form part without a filename
# ---------------------------------------------------------------------------

JSON = b'{"a":1}'
QUESTION = b'{"questions":[{"text":"hi"}]}'
PDF = b'%PDF-1.4 \xe2\xe3\xcf\xd3 \x00'


def _read(send, reads, content_type, content, filename=None):
    """``(lane, what its reader read or None)`` for one form part on a pipeline reading ``reads``."""
    pipeline = _Pipeline(*reads)
    status, answer = send(pipeline, *_form(('p', content_type, filename, content)))
    assert status == 200 and len(pipeline.objects) == 1
    return pipeline.objects[0].lane, pipeline.objects[0].read


@pytest.mark.parametrize(
    ('reads', 'content_type', 'content', 'lane'),
    [
        (['questions'], 'application/rocketride-question', QUESTION, 'questions'),
        (['questions', 'text'], 'application/rocketride-question+json', QUESTION, 'questions'),
        (['json'], 'application/json', JSON, 'json'),
        (['json', 'text'], 'application/json; charset=UTF-8', JSON, 'json'),
        (['json', 'text'], 'application/json', b'[1]', 'json'),
        (['tags'], 'application/pdf', PDF, 'raw'),
        (['tags', 'text'], 'application/pdf', PDF, 'raw'),
        (['tags', 'text'], 'application/json', JSON, 'raw'),
        (['tags', 'text'], 'application/zip', b'PK\x03\x04\x00\xff', 'raw'),
        (['image', 'text'], 'image/png', b'\x89PNG\r\n\x1a\n', 'image'),
        (['audio'], 'audio/wav', b'RIFF\xff', 'audio'),
        (['video'], 'video/mp4', b'\x00\x00ftyp', 'video'),
        (['json', 'text'], 'lane/json', JSON, 'json'),
    ],
)
def test_a_typed_part_reaches_the_reader_of_its_type_as_with_a_filename(send, reads, content_type, content, lane):
    """The part goes on under its type with its exact bytes, as the same part with a filename always did."""
    expected = (lane, content.decode('latin-1'))
    assert _read(send, reads, content_type, content) == expected
    assert _read(send, reads, content_type, content, filename='f.bin') == expected


STILL_TEXT = [
    'text/plain',
    'text/html',
    'text/xml',
    'text/csv; charset=utf-8',
    'application/x-ndjson',
    'application/xml',
    'application/yaml',
    'application/ld+json',
    'application/atom+xml',
    'application/openapi+yaml',
    'image/svg+xml',
    'model/gltf+json',
]
TEXT_BY_ITS_BYTES = [
    'multipart/form-data; charset=utf-8',  # what Android's Retrofit writes on a plain text field
    'application/x-www-form-urlencoded',
    'application/javascript',
    'application/x-json',
    'application/octet-stream',
    'message/rfc822',
]


@pytest.mark.parametrize(
    'reads', [['text'], ['text', 'json'], ['text', 'questions'], ['text', 'tags'], ['text', 'image']]
)
@pytest.mark.parametrize('content_type', [*STILL_TEXT, *TEXT_BY_ITS_BYTES])
def test_a_text_part_without_a_lane_of_its_own_still_arrives_as_text(send, reads, content_type):
    """A pipeline that reads text gets every kind of text there, whatever else it reads, as before."""
    assert _read(send, reads, content_type, b'a=1 \xc3\xa9') == ('text', 'a=1 é')
    if content_type in STILL_TEXT:
        assert _read(send, reads, content_type, b'a=1 \xe9') == ('text', 'a=1 é')


@pytest.mark.parametrize('reads', [['text'], ['text', 'questions'], ['text', 'image']])
@pytest.mark.parametrize('content', [JSON, b'[1]', b'{"a":"\xe9"}', b'"hello"', b'7', b'hello', b'{"a":NaN}'])
def test_json_arrives_as_text_where_nothing_reads_json(send, reads, content):
    """A JSON field sent to a pipeline that reads text alone works as before."""
    assert _read(send, reads, 'application/json', content) == ('text', content.decode('latin-1'))


@pytest.mark.parametrize(
    'content',
    [
        b'"a caption"',
        b'7',
        b'null',
        b'hello',
        b'',
        b'\xef\xbb\xbf{"a":1}',
        b'{"a":NaN}',
        b'[-Infinity]',
        b'[1e999]',
        b'[' * 99999,
        b'[' * 257 + b']' * 257,
        b'[' + b'9' * 400 + b']',
        b'[-' + b'9' * 400 + b']',
        b'[12345678901234567890123]',
        b'[-9223372036854775809]',
        b'["\\ud800"]',
    ],
    ids=['caption', 'number', 'null', 'word', 'empty', 'bom', 'nan', 'infinity', 'overflow']
    + ['unclosed', 'too-deep', 'too-big', 'too-small', 'inexact', 'inexact-below', 'half-a-character'],
)
def test_json_the_json_lane_refuses_stays_text(send, content):
    """Android sends each plain field as a bare JSON value; it arrived as text, and must not fail now."""
    assert _read(send, ['json', 'text'], 'application/json', content) == ('text', content.decode('utf-8'))


@pytest.mark.parametrize('content', [b'[18446744073709551615]', b'[-9223372036854775808]', b'[18446744073709551616]'])
def test_json_a_whole_number_kept_exactly_reaches_the_json_lane(send, content):
    """Inside 64 bits, or a double that is the number itself: the json lane takes it."""
    assert _read(send, ['json', 'text'], 'application/json', content) == ('json', content.decode('utf-8'))


@pytest.mark.parametrize('content_type', ['application/json', 'application/json; charset=iso-8859-1'])
def test_json_in_latin_1_reaches_the_json_lane_in_utf_8(send, content_type):
    """The json lane reads UTF-8 alone; where nothing reads JSON, the text reads right too."""
    _, read = _read(send, ['json', 'text'], content_type, b'{"a":"caf\xe9"}')
    assert read.encode('latin-1').decode('utf-8') == '{"a":"café"}'
    assert _read(send, ['text'], content_type, b'{"a":"caf\xe9"}') == ('text', '{"a":"café"}')


@pytest.mark.parametrize(
    'content_type',
    ['application/pdf', 'image/png', 'audio/wav', 'video/mp4', 'application/rocketride-question+json'],
)
def test_another_part_without_a_reader_does_what_it_does_with_a_filename(send, content_type):
    """Nothing reads it, and it is not turned into text."""
    without = _read(send, ['text'], content_type, QUESTION)
    assert without == _read(send, ['text'], content_type, QUESTION, filename='f.bin') == ('raw', None)


@pytest.mark.parametrize('content_type', [None, '', 'text', 'foo', '*/*', 'a b/c', '; charset=utf-8'])
@pytest.mark.parametrize(('content', 'text'), [(b'hello', 'hello'), (b'caf\xc3\xa9', 'café'), (b'caf\xe9', 'café')])
def test_a_part_that_names_no_type_is_text(send, content_type, content, text):
    """A plain form field stays text, old Latin-1 text included."""
    assert _read(send, ['text'], content_type, content) == ('text', text)


@pytest.mark.parametrize('content_type', ['application/octet-stream', 'application/zip', 'application/x-thing'])
def test_a_part_of_another_type_is_text_only_when_its_bytes_are(send, content_type):
    """Senders write such labels on a buffer of text and on a file alike."""
    assert _read(send, ['text', 'tags'], content_type, b'caf\xc3\xa9') == ('text', 'café')
    for content in (PDF, b'AB\xff\xfeCD', b'ends in a zero\x00'):
        assert _read(send, ['text', 'tags'], content_type, content) == ('raw', content.decode('latin-1'))


@pytest.mark.parametrize(
    ('charset', 'content', 'text'),
    [
        ('utf-8', b'caf\xe9', 'café'),
        ('us-ascii', b'caf\xc3\xa9', 'café'),
        ('us-ascii', b'caf\xe9', 'café'),
        ('x-unknown', b'caf\xe9', 'café'),
        ('iso-8859-1', b'caf\xe9', 'café'),
        ('iso-8859-1', b'caf\xc3\xa9', 'café'),
        ('windows-1252', b'\x93caf\xe9\x94', '\u201ccafé\u201d'),
        ('windows-1252', b'caf\xc3\xa9', 'café'),
        ('windows-1252', b'caf\xe9\x81', 'café\x81'),
        ('iso-8859-15', b'\xa4 caf\xe9', '€ café'),
        ('iso-8859-15', b'caf\xc3\xa9', 'café'),
        ('undefined', b'caf\xc3\xa9', 'café'),
        ('utf-7', b'a+b', 'a+b'),
        ('zlib', b'caf\xe9', 'café'),
        ('utf-16', b'cafe', 'cafe'),
        ('shift_jis', b'caf\xe9', 'café'),
        ('utf-16', 'café'.encode('utf-16'), 'café'),
        ('utf-16-le', 'cafe'.encode('utf-16-le'), 'cafe'),
        ('shift_jis', 'カフェ'.encode('shift_jis'), 'カフェ'),
        ('iso-2022-jp', 'カフェ'.encode('iso-2022-jp'), 'カフェ'),
    ],
)
@pytest.mark.parametrize('base', ['text/plain', 'text/html', 'application/xml', 'application/json'])
def test_the_text_of_a_part_reads_right_in_the_charset_it_names(send, base, charset, content, text):
    """The charset is believed when it can read the part; a wrong one does not break a part that read right before."""
    assert _read(send, ['text'], f'{base}; charset={charset}', content) == ('text', text)


def test_a_typed_form_keeps_its_order_names_and_numbers(send):
    """Repeated names are numbered in the order sent, and each object is named after its field."""
    parts = [('a', None, None, b'1'), ('f', 'text/plain', 'f.txt', b'2'), ('a', 'application/json', None, b'3')]
    pipeline = _Pipeline()
    _, answer = send(pipeline, *_form(*parts))
    objects = answer['data']['objects']
    assert list(objects) == ['a_0', 'f', 'a_1']
    assert [objects[key]['text'] for key in objects] == [['1'], ['2'], ['3']]
    names = [one.meta['name'] for one in pipeline.objects]
    assert names[0].startswith('a_0-') and names[1] == 'f.txt' and names[2].startswith('a_1-')


@pytest.mark.parametrize('content_type', ['text/xml', 'text/html', 'text/csv; charset=us-ascii', 'application/xml'])
def test_a_text_part_goes_on_as_plain_text_with_its_exact_bytes(send, content_type):
    """The file parser would drop the tags of a part read as XML or HTML; only the charset label is put right."""
    pipeline = _Pipeline('tags')
    send(pipeline, *_form(('p', content_type, None, b'<a b="caf\xe9"/>')))
    (one,) = pipeline.objects
    assert (one.data, one.mime_type) == (b'<a b="caf\xe9"/>', 'text/plain; charset=iso-8859-1')


@pytest.mark.parametrize(
    'charset', ["charset*=idna''utf-8", "charset*=undefined''utf-8", 'charset="\x00"', "charset*=\x00''x"]
)
def test_a_type_that_cannot_be_read_spoils_neither_its_part_nor_the_form(send, charset):
    """The part is text, as any part that names no type, and the other parts run."""
    pipeline = _Pipeline()
    parts = [('a', None, None, b'1'), ('b', f'text/plain; {charset}', None, b'2'), ('c', None, None, b'3')]
    status, _ = send(pipeline, *_form(*parts))
    assert (status, [one.read for one in pipeline.objects]) == (200, ['1', '2', '3'])


@pytest.mark.parametrize('filename', [None, 'f.bin'])
def test_the_first_of_two_types_counts(send, filename):
    """With a filename and without one alike."""
    twice = 'application/json\r\nContent-Type: text/plain'
    assert _read(send, ['json', 'text'], twice, JSON, filename) == ('json', JSON.decode())


def test_a_part_is_parsed_outside_the_event_loop(send, monkeypatch):
    """So other requests get their turn between the JSON parts of a large form."""
    threads = []

    def typed(mime_type, content, form_charset):
        """Note the thread."""
        threads.append(threading.current_thread())
        return body_mod.typed_field(mime_type, content, form_charset)

    monkeypatch.setattr(task_data_mod, 'typed_field', typed)
    _read(send, ['json'], 'application/json', JSON)
    assert len(threads) == 1 and threads[0] is not threading.main_thread()


@pytest.mark.parametrize('filename', ['f.txt', None])
def test_the_limit_on_the_number_of_parts_stays(send, filename):
    """1000 files and 1000 other parts, as Starlette sets it."""
    status, answer = send(_Pipeline(), *_form(*[('p', None, filename, b'')] * 1001))
    assert status == 400 and 'Maximum number of' in answer['error']['message']


def test_the_size_limit_of_a_part_without_a_filename_stays(send):
    """1 MiB per part, whatever its type; a part with a filename has no such limit."""
    big = b'x' * (1024 * 1024 + 1)
    for content_type in (None, 'application/pdf'):
        status, answer = send(_Pipeline(), *_form(('p', content_type, None, big)))
        assert status == 400 and 'maximum size' in answer['error']['message']
    assert send(_Pipeline(), *_form(('p', 'application/pdf', 'f.pdf', big)))[0] == 200


def _in_charset(charset, *parts):
    """A form (``_form``) whose own Content-Type names ``charset``."""
    _, body = _form(*parts)
    return [('Content-Type', f'multipart/form-data; boundary=BB; charset={charset}')], body


@pytest.mark.parametrize(
    ('charset', 'text'),
    [('windows-1251', 'привет'), ('cp1251', 'привет'), ('shift_jis', '日本'), ('Shift_JIS', '日本')],
)
@pytest.mark.parametrize('content_type', [None, 'text/plain'])
def test_a_part_that_names_no_charset_is_read_in_the_forms(send, charset, text, content_type):
    """As Starlette read a field up to 1.10: the charset of the form stands for the one the part does not name."""
    pipeline = _Pipeline('text')
    status, _ = send(pipeline, *_in_charset(charset, ('p', content_type, None, text.encode(charset))))
    assert status == 200 and [one.read for one in pipeline.objects] == [text]


def test_json_that_names_no_charset_is_read_in_the_forms(send):
    """The json lane gets it in UTF-8, as JSON in any charset the part names."""
    pipeline = _Pipeline('json')
    content = '{"a": "привет"}'.encode('cp1251')
    status, _ = send(pipeline, *_in_charset('windows-1251', ('p', 'application/json', None, content)))
    assert status == 200 and [(one.lane, one.data) for one in pipeline.objects] == [
        ('json', '{"a": "привет"}'.encode())
    ]


def test_the_charset_a_part_names_outranks_the_forms(send):
    """UTF-8 text that says so is UTF-8 in a windows-1251 form, though windows-1251 reads its bytes too."""
    pipeline = _Pipeline('text')
    part = ('p', 'text/plain; charset=utf-8', None, 'привет'.encode('utf-8'))
    status, _ = send(pipeline, *_in_charset('windows-1251', part))
    assert status == 200 and [one.read for one in pipeline.objects] == ['привет']


def test_the_parts_of_starlettes_parser_the_form_reader_uses_are_still_there():
    """``_FormParser`` reads Starlette's part being parsed, which Starlette does not publish: a change fails here, by name."""
    # The part and the four of its fields it reads
    assert dataclasses.is_dataclass(MultipartPart), 'starlette.formparsers.MultipartPart is no longer a dataclass'
    fields = {field.name for field in dataclasses.fields(MultipartPart)}
    assert {'field_name', 'data', 'file', 'item_headers'} <= fields, f'MultipartPart has only {sorted(fields)}'

    # The parser keeps the part on `_current_part`, the parsed parts on `items`, and ends a part in `on_part_end`
    async def empty():
        """No body."""
        yield b''

    parser = MultiPartParser(Headers({'Content-Type': 'multipart/form-data; boundary=BB'}), empty())
    assert isinstance(getattr(parser, '_current_part', None), MultipartPart), 'MultiPartParser._current_part is gone'
    assert isinstance(getattr(parser, 'items', None), list), 'MultiPartParser.items is gone'
    assert 'on_part_end' in vars(MultiPartParser), 'MultiPartParser.on_part_end is gone'

    # And through a real parse: a part without a filename keeps its type and bytes, the first of two types
    headers, body = _form(('a', 'application/json', None, JSON), ('b', 'text/plain', 'b.txt', b'file'))
    body = body.replace(
        b'Content-Type: application/json\r\n', b'Content-Type: application/json\r\nContent-Type: x/y\r\n'
    )

    async def arriving():
        """The form in one chunk."""
        yield body

    form = asyncio.run(body_mod._FormParser(Headers(dict(headers)), arriving()).parse())
    (name, field), (_, upload) = form.multi_items()
    assert (name, field) == ('a', body_mod.FormField(JSON, 'application/json', ''))
    assert upload.filename == 'b.txt' and upload.content_type == 'text/plain'


# ---------------------------------------------------------------------------
# R03-C08-04-b2: compressed bodies
# ---------------------------------------------------------------------------


def _body_read(pipeline):
    """``(text read, declared size or None)`` of the one object a raw body made."""
    (one,) = pipeline.objects
    return one.read, one.meta.get('size')


@pytest.mark.parametrize('word', ['gzip', 'x-gzip', ' GZIP ', 'identity, gzip', 'gzip,', 'utf-8, gzip'])
@pytest.mark.parametrize(
    'packed',
    [
        gzip.compress(b'hello'),
        gzip.compress(b'hel') + gzip.compress(b'lo'),
        gzip.compress(b'hello') + b'\0' * 700,
        gzip.compress(b'hel') + b'\0\0' + gzip.compress(b'lo') + b'\0',
    ],
    ids=['one-member', 'two-members', 'padded', 'members-and-padding'],
)
def test_a_gzip_body_is_read_as_the_same_body_sent_plain(send, word, packed):
    """The pipeline gets the content, and its size: never the packed length, never none (the parser skips size 0)."""
    pipeline = _Pipeline()
    status, answer = send(pipeline, [TEXT, ('Content-Encoding', word)], packed)
    assert (status, answer['data']['objectsCompleted']) == (200, 1)
    assert _body_read(pipeline) == ('hello', 5)


def test_a_gzip_form_is_read_as_the_same_form_sent_plain(send):
    """The whole form is packed, its parts are not: each part arrives as in the plain form."""
    headers, body = _form(('q', 'application/json', None, JSON), ('f', 'text/plain', 'f.txt', b'file'))
    pipeline = _Pipeline('text', 'json')
    status, _ = send(pipeline, [*headers, GZIP], gzip.compress(body))
    assert status == 200
    assert [(one.lane, one.read) for one in pipeline.objects] == [('json', JSON.decode()), ('text', 'file')]


def _in_members(content, size):
    """``content`` packed as many gzip members of ``size`` bytes each."""
    return b''.join(gzip.compress(content[at : at + size]) for at in range(0, len(content), size))


@pytest.mark.parametrize(
    ('lane', 'content_type'), [('json', 'application/json'), ('questions', 'application/rocketride-question')]
)
@pytest.mark.parametrize('size', [100, 1 << 20], ids=['many-members', 'one-member'])
def test_a_gzip_value_reaches_its_lane_whole(send, lane, content_type, size):
    """The json and questions lanes take one value per write, and many small members cost no write each."""
    content = json.dumps([{'text': f'line {n}'} for n in range(12_000)]).encode()
    assert 64 * 1024 * 3 < len(content) < 1024 * 1024
    pipeline = _Pipeline(lane)
    status, answer = send(pipeline, [('Content-Type', content_type), GZIP], _in_members(content, size))
    assert (status, answer['data']['objectsCompleted']) == (200, 1)
    (one,) = pipeline.objects
    assert one.data == content and one.writes == [len(content)] and len(one.values) == 1
    # Kept until it ended, so its size is known: one ordinary write for all the members
    assert one.parts == [] and one.meta['size'] == len(content)


def test_many_small_members_in_one_chunk_come_out_as_one_piece():
    """What one chunk unpacks to is put together, up to 1 MiB: no write for each member."""
    content = b'x' * 300_000

    async def go():
        """The body in one chunk; the pieces that come out."""

        async def arriving():
            """One chunk of 3000 members."""
            yield _in_members(content, 100)

        return [piece async for piece in body_mod._unpacked(arriving())]

    assert asyncio.run(go()) == [content]


def test_a_slow_gzip_body_goes_on_as_it_arrives():
    """What has arrived is passed on before more is waited for: a pipe that gets nothing for a minute is taken back."""
    content = random.Random(2).randbytes(3000)
    packed = gzip.compress(content)
    passed = []

    async def arriving():
        """Three chunks; note what was passed on when each next one was asked for."""
        for at in range(0, len(packed), 1100):
            yield packed[at : at + 1100]
            passed.append(len(b''.join(out)))

    out = []

    async def go():
        """Take the pieces as they come."""
        async for piece in body_mod._unpacked(arriving()):
            out.append(piece)

    asyncio.run(go())
    assert b''.join(out) == content
    assert len(passed) == 3 and passed[0] > 0 and passed[1] > passed[0] and passed[2] == 3000


def test_a_large_gzip_body_goes_on_in_writes_of_at_most_1_mib(send):
    """It is put together no further than that, so a large file is never held whole."""
    content = random.Random(1).randbytes(2_500_000)
    packed = gzip.compress(content)
    pipeline = _Pipeline('tags')
    send(pipeline, [('Content-Type', 'application/octet-stream'), GZIP], packed)
    (one,) = pipeline.objects
    assert one.data == content and len(one.writes) == 3 and max(one.writes) <= 1024 * 1024

    async def pieces():
        """What the body unpacks to when it arrives in one chunk."""

        async def arriving():
            """The whole body at once."""
            yield packed

        return [len(piece) async for piece in body_mod._unpacked(arriving())]

    # Even one chunk is unpacked in pieces of at most 1 MiB
    out = asyncio.run(pieces())
    assert sum(out) == len(content) and max(out) <= 1024 * 1024


# ---------------------------------------------------------------------------
# A plain body of any size is one value
# ---------------------------------------------------------------------------

#: JSON the json and the questions lane both take, larger than any one piece a body arrives in.
VALUE = json.dumps([{'text': f'line {n}'} for n in range(60_000)]).encode()


async def _in_chunks(content, size=50_000):
    """``content`` as a sender that does not say its length sends it."""
    for at in range(0, len(content), size):
        yield content[at : at + size]


def _ways(content_type):
    """Every way ``VALUE`` can be sent: name, headers and body."""
    raw = ('Content-Type', content_type)
    form, body = _form(('p', content_type, 'v.json', VALUE))
    return {
        'length-known': ([raw, ('Content-Length', str(len(VALUE)))], _in_chunks(VALUE)),
        'length-unknown': ([raw], _in_chunks(VALUE)),
        'length-unreadable': ([raw, ('Content-Length', 'many')], _in_chunks(VALUE)),
        'length-overruled': ([raw, ('Content-Length', '8'), ('Transfer-Encoding', 'chunked')], _in_chunks(VALUE)),
        'gzip': ([raw, GZIP], gzip.compress(VALUE)),
        'file-part': (form, body),
    }


@pytest.mark.parametrize(
    ('lane', 'content_type'), [('json', 'application/json'), ('questions', 'application/rocketride-question')]
)
@pytest.mark.parametrize(
    'way', ['length-known', 'length-unknown', 'length-unreadable', 'length-overruled', 'gzip', 'file-part']
)
def test_a_large_value_reaches_its_lane_whole_however_it_is_sent(send, way, lane, content_type):
    """A lane of values parses each write by itself: a body cut into writes was no JSON. Its object has its size."""
    headers, body = _ways(content_type)[way]
    pipeline = _Pipeline(lane)
    status, answer = send(pipeline, headers, body)
    assert (status, answer['data']['objectsCompleted']) == (200, 1)
    (one,) = pipeline.objects
    assert one.writes == [len(VALUE)] and one.data == VALUE and len(one.values) == 1
    # One streamed write: only its last piece says it ends, and it carries data, since the length is known
    assert [last for _, last in one.parts] == [False] * (len(one.parts) - 1) + [True]
    assert one.parts[-1][0] > 0
    # A body without a usable length was kept until it ended: the object opens with its real size
    assert one.meta['size'] == len(VALUE)


@pytest.mark.parametrize('content', [b'{"a": 1}', b'x' * 30])
def test_a_body_in_one_piece_is_one_ordinary_write(send, content):
    """The common call costs no round trip more than it did."""
    for headers, body in (([TEXT], content), _form(('p', 'text/plain', 'f.txt', content))):
        pipeline = _Pipeline('text')
        assert send(pipeline, headers, body)[0] == 200
        (one,) = pipeline.objects
        assert one.parts == [] and one.writes == [len(content)] and one.data == content


def test_an_empty_body_writes_nothing(send):
    """As before: the object is opened and closed."""
    for headers, body in (([TEXT], b''), _form(('p', 'text/plain', 'f.txt', b''))):
        pipeline = _Pipeline('text')
        assert send(pipeline, headers, body)[0] == 200
        (one,) = pipeline.objects
        assert one.parts == [] and one.writes == []


@pytest.mark.parametrize('way', ['length', 'gzip', 'chunks', 'gzip-in-chunks', 'empty-in-chunks'])
def test_a_file_opens_with_its_size_however_it_is_sent(send, way):
    """The parser skips an object of size 0 as empty: a file sent packed or in chunks opens with its real size."""
    content = b'' if way == 'empty-in-chunks' else PDF * 3000
    packed = gzip.compress(content) if 'gzip' in way else content
    body = packed if way in ('length', 'gzip') else _in_chunks(packed, 7000)
    headers = [('Content-Type', 'application/pdf'), *([GZIP] if 'gzip' in way else [])]
    pipeline = _Pipeline('tags')
    kept = []
    spooled = body_mod.spooled

    async def noted(pieces):
        """Note where the body was kept."""
        kept.append(await spooled(pieces))
        return kept[-1]

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(task_data_mod, 'spooled', noted)
        status, answer = send(pipeline, headers, body)
    assert (status, answer['data']['objectsCompleted']) == (200, 1)
    (one,) = pipeline.objects
    assert (one.lane, one.data, one.meta['size']) == ('raw', content, len(content))
    # Only a body without a usable length is kept, and what kept it is let go
    assert len(kept) == (way != 'length') and all(file.file.closed for file in kept)


@pytest.mark.parametrize(
    'way', ['chunks', 'gzip', 'gzip-in-chunks', 'endless-chunks', 'gzip-then-endless-padding', 'endless-empty-gzip']
)
def test_a_body_without_a_length_past_the_limit_is_refused_and_not_kept(send, way):
    """A body kept for its size has a bound: past it the request answers 413, nothing opens, and the kept bytes are let go.

    The bound counts the bytes received as well as what they unpack to: zero padding after a gzip
    body, or empty gzip members, unpack to nothing and are still stopped.
    """
    limit, sent = 64 * 1024, []
    content = random.Random(7).randbytes(limit + 1)
    endless_piece = {
        'endless-chunks': b'x' * 8192,
        'gzip-then-endless-padding': b'\0' * 8192,
        'endless-empty-gzip': gzip.compress(b'') * 400,
    }.get(way)

    async def endless():
        """A sender that never ends its body; the padding follows a small gzip body."""
        if way == 'gzip-then-endless-padding':
            yield gzip.compress(b'hello')
        while True:
            sent.append(len(endless_piece))
            yield endless_piece

    packed = gzip.compress(content) if 'gzip' in way else content
    body = endless() if endless_piece else packed if way == 'gzip' else _in_chunks(packed, 7000)
    headers = [('Content-Type', 'application/pdf'), *([GZIP] if 'gzip' in way else [])]
    pipeline = _Pipeline('tags')
    files = []
    real_file = body_mod.tempfile.SpooledTemporaryFile

    def tracked(*args, **kwargs):
        """The kept body's file, noted so the test sees it let go."""
        files.append(real_file(*args, **kwargs))
        return files[-1]

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(body_mod, 'CONST_HTTP_KEPT_MAX_BYTES', limit, raising=False)
        # Padding and empty members have a bound of their own, larger here, so this one is what stops them
        patch.setattr(body_mod, 'CONST_HTTP_UNPACK_EMPTY_MAX_BYTES', 1 << 40, raising=False)
        patch.setattr(body_mod.tempfile, 'SpooledTemporaryFile', tracked)
        status, answer = send(pipeline, headers, body)
    assert status == 413 and answer['status'] == 'Error'
    assert 'at most 65536 bytes' in answer['error']['message'] and 'Content-Length' in answer['error']['message']
    assert pipeline.objects == []
    assert len(files) == 1 and files[0].closed
    # An endless body is stopped once it passed the bound, not read to its end
    assert sum(sent) <= limit + 2 * len(endless_piece or b'') or not endless_piece


def _chunked_bomb(size=200 * 1024 * 1024):
    """A gzip body that unpacks to ``size`` zeros, sent in chunks."""
    return _in_chunks(gzip.compress(bytes(size), 9), 4096)


@pytest.mark.parametrize(
    'way', ['too-large', 'endless-too-large', 'gzip-stopped', 'gzip-damaged', 'refused-packing', 'gzip-form-too-large']
)
def test_an_answer_sent_before_a_body_in_chunks_ends_closes_the_connection(send, way):
    """Otherwise the server reads the rest of the body to keep the connection, and a body in chunks may never end."""

    async def endless():
        """A sender that never ends its body."""
        while True:
            yield b'x' * 8192

    headers, limit = [('Content-Type', 'application/pdf')], 64 * 1024
    form_headers, form = _form(*[(f'f{i}', 'text/plain', None, bytes(1_000_000)) for i in range(3)])
    body = {
        'too-large': lambda: _in_chunks(b'x' * (limit + 1), 7000),
        'endless-too-large': endless,
        'gzip-stopped': _chunked_bomb,
        'gzip-damaged': lambda: _in_chunks(gzip.compress(b'x')[:10] + b'\xff' * 50_000, 512),
        'refused-packing': lambda: _in_chunks(b'x' * 50_000, 512),
        'gzip-form-too-large': lambda: _in_chunks(gzip.compress(form) + b'x' * 50_000, 64),
    }[way]()
    if 'gzip' in way:
        headers.append(GZIP)
    if way == 'refused-packing':
        headers.append(('Content-Encoding', 'br'))
    if way == 'gzip-form-too-large':
        headers = [*form_headers, GZIP]
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(body_mod, 'CONST_HTTP_KEPT_MAX_BYTES', limit, raising=False)
        status, answer = send(_Pipeline('tags'), headers, body)
    assert status in (200, 400, 413)
    assert send.headers.get('connection') == 'close'


@pytest.mark.parametrize(
    'way',
    [
        'length',
        'chunks',
        'gzip',
        'gzip-cut-at-its-end',
        'refused-after-reading',
        'refused-without-a-body',
        'refused-before-a-body-with-a-length',
        'refused-packing-with-a-length',
        'gzip-stopped-with-a-length',
        'form',
        'form-in-chunks',
        'gzip-form-in-chunks',
    ],
)
def test_an_answer_keeps_the_connection_unless_a_body_in_chunks_is_left_unread(send, way):
    """A body read to its end keeps the connection; so does one with a length, whose rest is read so its caller hears the answer."""
    headers, fails = [('Content-Type', 'application/pdf')], []
    form_headers, form = _form(('p', 'application/pdf', 'f.pdf', PDF), ('q', 'text/plain', None, b'hello'))
    body = {
        'length': PDF,
        'chunks': _in_chunks(PDF, 7),
        'gzip': gzip.compress(PDF),
        'gzip-cut-at-its-end': _in_chunks(gzip.compress(PDF)[:-30], 7000),
        'refused-after-reading': _in_chunks(PDF, 7),
        'refused-without-a-body': b'',
        'refused-before-a-body-with-a-length': b'x' * 100_000,
        'refused-packing-with-a-length': b'x' * 100_000,
        'gzip-stopped-with-a-length': gzip.compress(bytes(200 * 1024 * 1024), 9),
        'form': form,
        'form-in-chunks': _in_chunks(form, 7),
        'gzip-form-in-chunks': _in_chunks(gzip.compress(form), 7),
    }[way]
    if way.startswith('gzip'):
        headers.append(GZIP)
    if way.startswith('refused') and way != 'refused-packing-with-a-length':
        fails = [('open', _refused('TASK_NOT_REGISTERED', 'no such pipeline'))]
    if way == 'refused-packing-with-a-length':
        headers.append(('Content-Encoding', 'br'))
    if 'form' in way:
        headers = [*form_headers, *([GZIP] if way.startswith('gzip') else [])]
    status, _ = send(_Pipeline('tags', fails=fails), headers, body)
    assert status == (400 if way.startswith('refused') else 200)
    assert send.headers.get('connection') != 'close'


def test_a_body_without_a_length_is_read_whole_before_a_refused_open_answers(send):
    """The order this PR keeps: the open, where a missing pipeline or a lack of access is found, needs the size, so it comes after the body."""
    read = []

    async def counted():
        """The body, noting how much of it was read."""
        for at in range(0, 300_000, 10_000):
            read.append(10_000)
            yield b'x' * 10_000

    pipeline = _Pipeline('tags', fails=[('open', _refused('TASK_NOT_REGISTERED', 'no such pipeline'))])
    status, answer = send(pipeline, [('Content-Type', 'application/pdf')], counted())
    assert (status, answer['error']['code']) == (400, 'TASK_NOT_REGISTERED')
    assert sum(read) == 300_000 and pipeline.objects == []
    # Past the bound, the bound answers first: the open never comes
    read.clear()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(body_mod, 'CONST_HTTP_KEPT_MAX_BYTES', 100_000, raising=False)
        status, answer = send(pipeline, [('Content-Type', 'application/pdf')], counted())
    assert status == 413 and sum(read) <= 110_000


def test_a_body_kept_for_its_size_may_reach_the_limit_exactly():
    """The bound is the most a kept body holds: as many bytes pass, one more is refused, and the file is let go."""

    async def pieces(n):
        """``n`` bytes in pieces of 1000."""
        for at in range(0, n, 1000):
            yield b'y' * min(1000, n - at)

    async def keep(n):
        file = await body_mod.spooled(pieces(n), 5000)
        try:
            return file.size, await file.read()
        finally:
            await file.close()

    assert asyncio.run(keep(5000)) == (5000, b'y' * 5000)
    with pytest.raises(body_mod.BodyTooLarge, match='at most 5000 bytes'):
        asyncio.run(keep(5001))


def test_the_limit_of_a_kept_body_is_the_largest_message_an_sdk_sends():
    """250 MiB: the most one SDK message (and one JSON value) carries; a body with a length streams and has no such bound."""
    from ai.constants import CONST_WEB_WS_MAX_SIZE

    assert body_mod.CONST_HTTP_KEPT_MAX_BYTES == CONST_WEB_WS_MAX_SIZE == 250 * 1024 * 1024
    # The refusal names it as a caller reads it
    assert body_mod._amount(body_mod.CONST_HTTP_KEPT_MAX_BYTES) == '250 MiB'


def test_a_body_with_a_length_past_the_kept_limit_still_streams(send):
    """Only a body that must be kept has the bound: one that says its length goes on as it arrives, whatever its size."""
    content = PDF * 3000
    pipeline = _Pipeline('tags')
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(body_mod, 'CONST_HTTP_KEPT_MAX_BYTES', 1000, raising=False)
        status, answer = send(pipeline, [('Content-Type', 'application/pdf')], content)
    assert (status, answer['data']['objectsCompleted']) == (200, 1)
    (one,) = pipeline.objects
    assert (one.data, one.meta['size']) == (content, len(content))


def test_another_lane_gets_each_piece_as_it_arrives():
    """A file is not kept for its end, and no piece waits for the next one."""
    pipe = _Pipe(_Pipeline('tags'), {}, 'application/octet-stream', None)
    pipe.lane = 'raw'
    seen = []

    async def arriving():
        """Three pieces; note what the pipe had when each next one was asked for."""
        for piece in (b'one', b'', b'two', b'three'):
            yield piece
            seen.append(pipe.data)

    assert asyncio.run(body_mod.write_body(pipe, arriving(), None)) == 11
    assert seen == [b'one', b'one', b'onetwo', b'onetwothree']
    assert pipe.writes == [3, 3, 5]


@pytest.mark.parametrize('length', [None, 0], ids=['none', 'zero'])
def test_a_value_whose_length_is_not_known_is_ended_after_its_last_piece(length):
    """No length, or 0, says nothing: the write ends with an empty piece once the body has, and the value is whole."""
    pipe = _Pipe(_Pipeline('json'), {}, 'application/json', None)
    pipe.lane = 'json'
    assert asyncio.run(body_mod.write_body(pipe, _in_chunks(VALUE), length)) == len(VALUE)
    assert pipe.values and pipe.data == VALUE and len(pipe.values) == 1
    assert pipe.parts[-1] == (0, True) and all(not last for _, last in pipe.parts[:-1])


def test_a_body_its_sender_cuts_short_never_ends_its_value():
    """What arrived may be valid JSON by itself: it is not the value the sender meant."""
    pipe = _Pipe(_Pipeline('json'), {}, 'application/json', None)
    pipe.lane = 'json'

    async def cut():
        """A whole value and some spaces, then the sender is gone."""
        yield b'{"a": 1}'
        yield b'   '
        raise ClientDisconnect()

    with pytest.raises(ClientDisconnect):
        asyncio.run(body_mod.write_body(pipe, cut(), 900))
    assert pipe.values == [] and pipe.parts == [(8, False), (3, False)]


@pytest.mark.parametrize('body', [b'', b'h', b'hello', b'\x1f', b'\x1fhello', b'\0\0hello'])
def test_a_body_labelled_gzip_that_is_not_goes_on_as_it_is(send, body):
    """A proxy that unpacks the body and leaves the header sends such a one."""
    pipeline = _Pipeline()
    status, _ = send(pipeline, [TEXT, GZIP], body)
    assert status == 200 and pipeline.objects[0].data == body


@pytest.mark.parametrize(
    ('content_type', 'word'),
    [
        ('application/gzip', 'gzip'),
        ('application/x-gzip', 'gzip'),
        ('application/gzip', 'x-gzip'),
        ('Application/GZIP; charset=binary', 'gzip'),
        ('application/zip', 'zip'),
        ('application/x-zip-compressed', 'zip'),
        ('application/x-bzip2', 'bzip2'),
        ('application/zstd', 'zstd'),
    ],
)
def test_a_packed_file_labelled_twice_is_stored_packed(send, content_type, word):
    """The type says the packed file is what is sent, so it is not unpacked and not refused."""
    packed = gzip.compress(b'hello')
    pipeline = _Pipeline('tags')
    status, _ = send(pipeline, [('Content-Type', content_type), ('Content-Encoding', word)], packed)
    assert status == 200 and _body_read(pipeline) == (packed.decode('latin-1'), len(packed))


@pytest.mark.parametrize('content_type', ['text/plain', 'application/octet-stream', 'multipart/form-data; boundary=BB'])
@pytest.mark.parametrize(
    'lines',
    [
        ['br'],
        ['zstd'],
        ['deflate'],
        ['compress'],
        ['x-compress'],
        ['aes128gcm'],
        ['dcb'],
        ['dcz'],
        ['exi'],
        ['pack200-gzip'],
        ['snappy'],
        ['lz4'],
        ['lzma'],
        ['xz'],
        ['bzip2'],
        ['zip'],
        ['gz'],
        ['brotli'],
        ['BR'],
        ['gzip, gzip'],
        ['gzip, br'],
        ['gzip', 'br'],
        ['identity', 'br'],
    ],
    ids=lambda lines: '+'.join(lines),
)
def test_a_packing_that_is_not_unpacked_is_refused_before_anything_opens(send, content_type, lines):
    """The answer names what was sent and what is taken."""
    pipeline = _Pipeline()
    headers = [('Content-Type', content_type), *(('Content-Encoding', line) for line in lines)]
    status, answer = send(pipeline, headers, b'packed')
    assert (status, answer['error']['code']) == (400, TaskError.INVALID_ARGUMENT)
    sent = ', '.join(lines).lower().removeprefix('identity, ')
    assert f'"{sent}"' in answer['error']['message'] and 'gzip' in answer['error']['message']
    assert pipeline.connected == 0


@pytest.mark.parametrize('line', ['', 'identity', ' , ', 'utf-8', 'aws-chunked', 'none'])
def test_a_body_that_names_no_packing_goes_on_as_it_is(send, line):
    """A charset written into the wrong header is no packing, and the body keeps its declared size."""
    pipeline = _Pipeline()
    status, _ = send(pipeline, [TEXT, ('Content-Encoding', line)], b'hello')
    assert status == 200 and _body_read(pipeline) == ('hello', 5)


BROKEN = {
    'cut-in-the-data': gzip.compress(b'hello' * 50)[:-12],
    'cut-in-the-trailer': gzip.compress(b'hello')[:-3],
    'only-the-magic': b'\x1f\x8b',
    'damaged': gzip.compress(b'hello')[:-8] + b'\0' * 8,
    'not-deflate': b'\x1f\x8b\x08\x00\x00\x00\x00\x00\x00\x03\xff\xff\xff',
    'followed-by-text': gzip.compress(b'hello') + b'more',
    'followed-by-one-byte': gzip.compress(b'hello') + b'm',
    'second-member-cut': gzip.compress(b'hello') + gzip.compress(b'hello')[:-3],
}


@pytest.mark.parametrize('name', BROKEN)
def test_a_broken_gzip_body_opens_nothing_and_says_why(send, name):
    """What arrived is not the whole body: the object fails with a clear error, and nothing ran on any of it."""
    pipeline = _Pipeline()
    status, answer = send(pipeline, [TEXT, GZIP], BROKEN[name])
    assert (status, answer['data']['objectsCompleted']) == (200, 0)
    assert 'gzip body' in answer['data']['objects']['body']['error']['message']
    assert pipeline.objects == []


@pytest.mark.parametrize('broken', ['cut', 'damaged'])
def test_a_broken_gzip_form_is_refused_and_nothing_runs(send, broken):
    """A form is read whole before any part is sent on, so a broken one is refused like any broken form."""
    headers, body = _form(('a', None, None, b'1'), ('b', None, 'b.txt', b'2'))
    packed = gzip.compress(body)
    packed = packed[:-4] if broken == 'cut' else packed[:-8] + b'\0' * 8
    pipeline = _Pipeline()
    status, answer = send(pipeline, [*headers, GZIP], packed)
    assert status == 400 and 'gzip body' in answer['error']['message']
    assert pipeline.objects == []


def _bomb(mib):
    """``mib`` MiB of zero bytes, packed: about a thousandth of that."""
    packer = zlib.compressobj(9, wbits=31)
    return b''.join(packer.compress(b'\0' * (1 << 20)) for _ in range(mib)) + packer.flush()


def test_a_small_body_that_unpacks_to_gigabytes_is_stopped(send):
    """It is stopped at the limit while it is kept, before its object opens, without ever holding what it unpacks to."""
    bomb = _bomb(2048)
    pipeline = _Pipeline(keep=False)
    kept = []
    spooled = body_mod.spooled

    async def counted(pieces):
        """Note the size of each piece kept."""

        async def each():
            """The pieces, as they come."""
            async for piece in pieces:
                kept.append(len(piece))
                yield piece

        return await spooled(each())

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(task_data_mod, 'spooled', counted)
        tracemalloc.start()
        try:
            status, answer = send(pipeline, [('Content-Type', 'application/octet-stream'), GZIP], bomb)
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
    message = answer['data']['objects']['body']['error']['message']
    assert status == 200 and pipeline.objects == []
    assert '1 MiB' in message and 'send it unpacked' in message
    assert max(kept) <= 1024 * 1024
    assert sum(kept) <= max(1024 * 1024, 100 * len(bomb))
    assert peak < 32 * 1024 * 1024


def test_a_form_that_unpacks_to_gigabytes_is_refused(send):
    """The same limit holds for a form, where the unpacked file would fill the disk."""
    packer = zlib.compressobj(9, wbits=31)
    headers, body = _form(('f', 'application/octet-stream', 'f.bin', b''))
    head = body[: body.index(b'\r\n\r\n') + 4]
    packed = packer.compress(head) + b''.join(packer.compress(b'\0' * (1 << 20)) for _ in range(300)) + packer.flush()
    pipeline = _Pipeline()
    status, answer = send(pipeline, [*headers, GZIP], packed)
    assert status == 400 and 'send it unpacked' in answer['error']['message']
    assert pipeline.objects == []


def test_a_small_gzip_form_of_many_fields_is_stopped_before_it_fills_memory(send):
    """Fields without a filename are held in memory: a form may unpack past the ratio by 1 MiB only."""
    headers, body = _form(*[(f'f{n}', None, None, b'x' * 1_000_000) for n in range(99)])
    packed = gzip.compress(body, 9)
    assert len(packed) < 200_000
    del body
    pipeline = _Pipeline()
    tracemalloc.start()
    try:
        status, answer = send(pipeline, [*headers, GZIP], packed)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert status == 400 and '1 MiB' in answer['error']['message'] and 'send it unpacked' in answer['error']['message']
    assert pipeline.objects == []
    assert peak < 48 * 1024 * 1024


def test_a_small_gzip_form_that_packs_very_well_still_passes(send):
    """Up to 1 MiB, the ratio does not count: ten fields of 50 KB that pack to a few hundred bytes go on."""
    headers, body = _form(*[(f'f{n}', None, None, b'x' * 50_000) for n in range(10)])
    pipeline = _Pipeline()
    status, answer = send(pipeline, [*headers, GZIP], gzip.compress(body, 9))
    assert (status, answer['data']['objectsCompleted']) == (200, 10)


def _salted(size, seed):
    """``size`` bytes that pack about 15 to 1 with gzip: far below the 100 to 1 the ratio stops."""
    content = bytearray(size)
    salt = random.Random(seed)
    for at in range(0, size, 40):
        content[at] = salt.randrange(256)
    return bytes(content)


def test_a_gzip_form_that_packs_less_than_the_ratio_is_stopped_past_16_mib_held(send):
    """Parts held in memory are bounded as such: 20 fields of 1 MB that pack 15 to 1 are refused, nothing runs."""
    headers, body = _form(*[(f'f{n}', None, None, _salted(1_000_000, n)) for n in range(20)])
    packed = gzip.compress(body, 6)
    assert 5 < len(body) / len(packed) < 100
    pipeline = _Pipeline()
    status, answer = send(pipeline, [*headers, GZIP], packed)
    assert status == 400 and pipeline.objects == []
    assert '16 MiB' in answer['error']['message'] and 'send it unpacked' in answer['error']['message']


@pytest.mark.parametrize('kind', ['fields', 'small-files', 'fields-and-small-files'])
def test_what_a_gzip_form_holds_in_memory_counts_fields_and_small_files_alike(send, monkeypatch, kind):
    """A file part of up to 1 MiB is held in memory like a field: either kind, or both together, pass the bound."""
    monkeypatch.setattr(body_mod, 'CONST_HTTP_UNPACK_FORM_HELD_MAX_BYTES', 3_000_000)
    parts = {
        'fields': [(f'f{n}', None, None, _salted(800_000, n)) for n in range(4)],
        'small-files': [(f'f{n}', 'application/pdf', f'{n}.pdf', _salted(800_000, n)) for n in range(4)],
        'fields-and-small-files': [
            (f'f{n}', 'application/pdf', f'{n}.pdf' if n % 2 else None, _salted(800_000, n)) for n in range(4)
        ],
    }[kind]
    headers, body = _form(*parts)
    status, answer = send(_Pipeline(), [*headers, GZIP], gzip.compress(body, 6))
    assert status == 400 and 'more than 3000000 bytes in memory' in answer['error']['message']
    # One part fewer is held: it goes on
    headers, body = _form(*parts[:3])
    status, answer = send(_Pipeline(), [*headers, GZIP], gzip.compress(body, 6))
    assert (status, answer['data']['objectsCompleted']) == (200, 3)


def test_files_past_1_mib_go_to_disk_and_do_not_count_as_held(send):
    """Starlette moves a file part past 1 MiB to disk: twenty of 1.5 MB, packed 15 to 1, go on as before."""
    headers, body = _form(*[(f'f{n}', 'application/pdf', f'{n}.pdf', _salted(1_500_000, n)) for n in range(20)])
    pipeline = _Pipeline(keep=False)
    status, answer = send(pipeline, [*headers, GZIP], gzip.compress(body, 6))
    assert (status, answer['data']['objectsCompleted']) == (200, 20)


def test_a_plain_form_has_no_bound_on_what_it_holds(send, monkeypatch):
    """The bound is for a gzip form, whose sender sends far less than it holds; a plain form is read as Starlette reads it."""
    monkeypatch.setattr(body_mod, 'CONST_HTTP_UNPACK_FORM_HELD_MAX_BYTES', 1000)
    status, answer = send(_Pipeline(), *_form(*[(f'f{n}', None, None, b'x' * 5000) for n in range(3)]))
    assert (status, answer['data']['objectsCompleted']) == (200, 3)


def _endless_gzip(kind, sent):
    """A gzip body that never ends: zero padding after a small member, or empty members; ``sent`` counts its bytes."""

    async def body():
        if kind == 'padding':
            yield gzip.compress(b'hello')
        piece = b'\0' * 4096 if kind == 'padding' else gzip.compress(b'') * 200
        while True:
            sent.append(len(piece))
            yield piece

    return body()


@pytest.mark.parametrize('kind', ['padding', 'empty-members'])
def test_endless_padding_or_empty_members_stop_a_gzip_body_past_64_kib(send, kind):
    """They unpack to nothing, so no ratio stops them: past 64 KiB of them the body is stopped, raw or a form."""
    sent = []
    pipeline = _Pipeline()
    status, answer = send(pipeline, [TEXT, GZIP], _endless_gzip(kind, sent))
    message = answer['data']['objects']['body']['error']['message']
    assert status == 200 and pipeline.objects == []
    assert '64 KiB' in message and 'padding or empty members' in message
    assert sum(sent) <= 64 * 1024 + 8192
    # A form: refused with 400, read no further
    sent.clear()
    headers, form = _form(('a', None, None, b'1'))

    async def form_then(rest):
        yield gzip.compress(form)
        async for piece in rest:
            yield piece

    status, answer = send(pipeline, [*headers, GZIP], form_then(_endless_gzip(kind, sent)))
    assert status == 400 and '64 KiB' in answer['error']['message'] and pipeline.objects == []
    assert sum(sent) <= 64 * 1024 + 8192


@pytest.mark.parametrize('kind', ['padding', 'empty-members'])
def test_padding_and_empty_members_up_to_64_kib_still_pass(kind):
    """Exactly 64 KiB of them, between and after real members, change nothing."""
    allowance = 64 * 1024
    empty = gzip.compress(b'')
    filler = b'\0' * allowance if kind == 'padding' else empty * (allowance // len(empty))
    spare = allowance - len(filler)
    packed = gzip.compress(b'hel') + filler + gzip.compress(b'lo') + b'\0' * spare

    async def read(data):
        return b''.join([piece async for piece in body_mod._unpacked(_in_chunks(data, 5000))])

    assert asyncio.run(read(packed)) == b'hello'
    with pytest.raises(body_mod.BrokenBody, match='64 KiB'):
        asyncio.run(read(packed + b'\0'))


def test_the_bounds_on_a_form_held_and_on_padding_are_16_mib_and_64_kib():
    """The numbers the docs page and the CHANGELOG give."""
    assert body_mod.CONST_HTTP_UNPACK_FORM_HELD_MAX_BYTES == 16 * 1024 * 1024
    assert body_mod.CONST_HTTP_UNPACK_EMPTY_MAX_BYTES == 64 * 1024


def test_a_gzip_form_that_unpacks_past_the_kept_bound_answers_413(send, monkeypatch):
    """What a form unpacks to is bounded as a raw body is: a file part past the bound is not written on (413)."""
    monkeypatch.setattr(body_mod, 'CONST_HTTP_KEPT_MAX_BYTES', 4 * 1024 * 1024)
    monkeypatch.setattr(body_mod, 'CONST_HTTP_UNPACK_MAX_RATIO', 10**9)  # only the bound may stop it
    headers, body = _form(('f', 'application/octet-stream', 'f.bin', b'\0' * (8 * 1024 * 1024)))
    pipeline = _Pipeline()
    status, answer = send(pipeline, [*headers, GZIP], gzip.compress(body, 9))
    assert status == 413 and answer['status'] == 'Error'
    assert pipeline.objects == []


def _arriving(body, read):
    """``body`` as a sender streams it, in 64 KiB chunks, each counted in ``read`` as the server pulls it."""

    async def chunks():
        for start in range(0, len(body), 64 * 1024):
            piece = body[start : start + 64 * 1024]
            read.append(len(piece))
            yield piece

    return chunks()


FORM_TOO_LARGE = (
    'A form may be at most 4 MiB in all, its files included: send fewer or smaller files, '
    "or send one large file alone as the request's body"
)


@pytest.mark.parametrize(
    'question',
    [[('question', 'application/rocketride-question', None, b'{"questions":[{"text":"hi"}]}')], []],
    ids=['question form', 'plain form'],
)
def test_a_form_whose_parts_add_up_past_the_bound_answers_413_as_it_arrives(send, monkeypatch, question):
    """The parser keeps a form whole before any part is used, so the whole form is bounded while it streams in."""
    monkeypatch.setattr(body_mod, 'CONST_HTTP_KEPT_MAX_BYTES', 4 * 1024 * 1024)
    files = [(f'f{i}', 'image/png', f'{i}.png', b'\0' * (3 * 1024 * 1024)) for i in range(4)]
    headers, body = _form(*question, *files)
    pipeline, read = _Pipeline(), []

    status, answer = send(pipeline, headers, _arriving(body, read))

    assert (status, answer['status'], answer.get('error', {}).get('message')) == (413, 'Error', FORM_TOO_LARGE)
    assert pipeline.objects == []
    assert sum(read) < 6 * 1024 * 1024 < len(body)  # refused once past the bound; the rest was never read


def test_a_plain_form_just_under_the_bound_is_read_whole(send, monkeypatch):
    monkeypatch.setattr(body_mod, 'CONST_HTTP_KEPT_MAX_BYTES', 4 * 1024 * 1024)
    headers, body = _form(*[(f'f{i}', 'text/plain', f'{i}.txt', b'a' * (1024 * 1024)) for i in range(3)])
    assert len(body) < 4 * 1024 * 1024
    pipeline = _Pipeline()

    status, answer = send(pipeline, headers, _arriving(body, []))

    assert (status, answer['status']) == (200, 'OK') and len(pipeline.objects) == 3


def test_a_gzip_form_whose_packed_bytes_pass_the_bound_answers_413_as_it_arrives(send, monkeypatch):
    """Empty deflate blocks unpack to nothing, so neither the ratio nor the unpacked bound stops them: what is received is bounded too."""
    monkeypatch.setattr(body_mod, 'CONST_HTTP_KEPT_MAX_BYTES', 4 * 1024 * 1024)
    headers, form = _form(('0', 'text/plain', '0.txt', b'hello'))
    cut = form.index(b'hello') + len(b'hello')
    packer = zlib.compressobj(6, wbits=31)
    packed = packer.compress(form[:cut]) + packer.flush(zlib.Z_SYNC_FLUSH)
    # 8 MiB of empty stored blocks inside the member, then the rest of the form and the gzip trailer
    packed += b'\x00\x00\x00\xff\xff' * (8 * 1024 * 1024 // 5)
    packed += packer.compress(form[cut:]) + packer.flush()
    assert gzip.decompress(packed) == form
    pipeline, read = _Pipeline(), []

    status, answer = send(pipeline, [*headers, GZIP], _arriving(packed, read))

    assert (status, answer['status'], answer.get('error', {}).get('message')) == (413, 'Error', FORM_TOO_LARGE)
    assert pipeline.objects == []
    assert sum(read) <= 4 * 1024 * 1024 + 64 * 1024 < len(packed)  # refused once past the bound; the rest never read


class _ClosedByNobody(list):
    """Starlette's list of the files it closes on a failure, kept empty: Starlette 1.5.0 closes them for its own errors and OSError only."""

    def append(self, file):
        """Keep nothing."""


@pytest.mark.parametrize('starlette', ['closes on any failure', 'closes on its own errors only'])
def test_a_form_refused_for_its_bound_closes_every_file_it_opened(starlette):
    """A ``BodyTooLarge`` (a ``ValueError``) closes the parts' spooled files whatever Starlette closes itself."""
    headers, body = _form(('a', 'text/plain', 'a.txt', b'a' * 1000), ('b', 'text/plain', 'b.txt', b'b' * 100_000))
    stream = body_mod._at_most(_in_chunks(body, 4096), 50_000, body_mod._form_too_large)
    parser = body_mod._FormParser(Headers(dict(headers)), stream)
    if starlette == 'closes on its own errors only':
        parser._files_to_close_on_error = _ClosedByNobody()

    with pytest.raises(body_mod.BodyTooLarge):
        asyncio.run(parser.parse())

    # The first part ended and was kept; the second was being written when the bound was passed
    ((_, first),) = parser.items
    second = parser._current_part.file
    assert (first.file.closed, second.file.closed) == (True, True)


def _padded_form(pad):
    """``(headers, body)`` of a form of one file part that also carries the header ``X-Pad`` of ``pad`` bytes."""
    body = (
        b'--BB\r\nContent-Disposition: form-data; name="f"; filename="f.txt"\r\nX-Pad: '
        + b'x' * pad
        + b'\r\n\r\nhello\r\n--BB--\r\n'
    )
    return [('Content-Type', 'multipart/form-data; boundary=BB')], body


def test_a_long_part_header_is_refused_as_it_arrives(send):
    """
    The form parser bounds each header line of a part to 4 KiB and 128 bytes (python-multipart 0.0.34 and later).

    Without that bound (python-multipart 0.0.22), a part's header was held whole and parsed
    at about 2 MB/s on the event loop, so one of 32 MiB took 18 s. Here one of 1 MiB is
    refused in its first chunk.
    """
    headers, body = _padded_form(1024 * 1024)
    pipeline, read = _Pipeline(), []

    status, answer = send(pipeline, headers, _arriving(body, read))

    assert (status, pipeline.objects) == (400, []) and 'Invalid multipart data' in answer['error']['message']
    assert sum(read) <= 2 * 64 * 1024 < len(body)  # refused in the chunk that passed the bound; the rest never read


def test_a_part_header_of_4_kib_is_read(send):
    """A long header a form library may write (a 4 KiB line) is read as any other."""
    pipeline = _Pipeline()

    status, answer = send(pipeline, *_padded_form(4096))

    assert (status, answer['status'], len(pipeline.objects)) == (200, 'OK', 1)


def test_a_small_gzip_body_does_not_unpack_to_100_mib(send):
    """101,962 bytes that unpack to 100 MiB are stopped near 1 MiB, before a lane holds the whole value."""
    packer = zlib.compressobj(9, wbits=31)
    packed = b''.join(packer.compress(b'\0' * (1 << 20)) for _ in range(100)) + packer.flush()
    assert len(packed) < 110_000
    pipeline = _Pipeline()
    _, answer = send(pipeline, [('Content-Type', 'application/json'), GZIP], packed)
    assert 'send it unpacked' in answer['data']['objects']['body']['error']['message']
    assert pipeline.objects == []


def test_the_limit_of_a_form_is_1_mib():
    """The number the docs page and the CHANGELOG give."""
    assert body_mod.CONST_HTTP_UNPACK_FORM_MAX_BYTES == 1024 * 1024


@pytest.mark.parametrize(
    ('limit', 'ratio', 'stopped'), [(1000, 5, True), (1000, 5000, False), (100_000, 5, False)], ids=str
)
def test_a_body_is_stopped_only_past_both_limits(send, monkeypatch, limit, ratio, stopped):
    """A large file that packs well passes, and so does a small one that packs very well."""
    monkeypatch.setattr(body_mod, 'CONST_HTTP_UNPACK_MAX_BYTES', limit)
    monkeypatch.setattr(body_mod, 'CONST_HTTP_UNPACK_MAX_RATIO', ratio)
    _, answer = send(_Pipeline(), [TEXT, GZIP], gzip.compress(b'x' * 50_000))
    assert ('error' in answer['data']['objects']['body']) == stopped


def test_the_limits_are_1_mib_and_100_times():
    """The numbers the docs page and the CHANGELOG give."""
    assert (body_mod.CONST_HTTP_UNPACK_MAX_BYTES, body_mod.CONST_HTTP_UNPACK_MAX_RATIO) == (1024 * 1024, 100)


def test_the_limit_counts_every_byte_received_so_far(monkeypatch):
    """A file that packs little at first and very well at its end passes; the other way round it is stopped."""
    monkeypatch.setattr(body_mod, 'CONST_HTTP_UNPACK_MAX_BYTES', 1000)
    monkeypatch.setattr(body_mod, 'CONST_HTTP_UNPACK_MAX_RATIO', 5)
    little, well = gzip.compress(random.Random(1).randbytes(50_000)), gzip.compress(b'x' * 100_000)

    async def unpacked(*chunks):
        """The length of what comes out when the body arrives in these chunks."""

        async def arriving():
            """The chunks, one after the other."""
            for chunk in chunks:
                yield chunk

        return sum([len(piece) async for piece in body_mod._unpacked(arriving())])

    assert asyncio.run(unpacked(little, well)) == 150_000
    with pytest.raises(body_mod.BrokenBody, match='bytes received by then'):
        asyncio.run(unpacked(well, little))


def test_a_body_of_many_members_lets_other_requests_in():
    """Between two members too, not only between two chunks of the body."""

    async def go():
        """Count the turns another task gets while one chunk of 500 empty members is unpacked."""
        turns = 0

        async def other():
            """Another request."""
            nonlocal turns
            while True:
                turns += 1
                await asyncio.sleep(0)

        async def arriving():
            """One chunk."""
            yield gzip.compress(b'') * 500

        task = asyncio.create_task(other())
        assert [piece async for piece in body_mod._unpacked(arriving())] == []
        task.cancel()
        return turns

    assert asyncio.run(go()) >= 500


@pytest.mark.parametrize('size', [1, 2, 3, 7, 1000])
def test_the_pieces_a_body_arrives_in_change_nothing(size):
    """The two first bytes, the members and the padding may be cut anywhere."""
    content = bytes(range(256)) * 40
    packed = gzip.compress(content[:5000]) + b'\0\0\0' + gzip.compress(content[5000:]) + b'\0'

    async def arriving(data):
        """The body, ``size`` bytes at a time."""
        for start in range(0, len(data), size):
            yield data[start : start + size]

    async def read(data):
        """Everything that comes out."""
        return b''.join([piece async for piece in body_mod._unpacked(arriving(data))])

    assert asyncio.run(read(packed)) == content
    assert asyncio.run(read(b'\x1fplain')) == b'\x1fplain'
    assert asyncio.run(read(bz2.compress(b'x'))) == bz2.compress(b'x')
