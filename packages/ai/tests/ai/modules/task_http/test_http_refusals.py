"""
What ``/webhook`` and ``/task/data`` answer.

Every request here is a real HTTP request to the real handler (``task_Data``)
over ASGI. Only the sign-in and the pipeline behind it are stand-ins (``_Pipeline``): it
refuses or fails where a test says so, and otherwise routes each object with
the data connection's own lane rules and text decoder, so a test sees which
lane an object reaches and what it reads there.

- R02-C01-03-b1: a refused call answers 400, not 200
- R02-C09-03-b2: a key in the URL of ``/task`` is ignored
"""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI, Request

from ai.modules.data.data_conn import DataConn, _declared_charset, _text_decoder
from ai.modules.task.store_gate import require_account_key
from ai.modules.task.task_control import Listing
from ai.modules.task_http import task_data as task_data_mod
from rocketlib import IJson
from rocketride.core.exceptions import PipeException

TEXT = ('Content-Type', 'text/plain')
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

    async def cancel(self):
        """Give the object up: nothing the pipeline holds of it is processed."""
        self.cancelled = True

    async def close(self):
        """Process the object: what the lane's reader received, or nothing when no component reads it."""
        self._step('close')
        self.closed = True
        return {} if self.read is None else {self.lane: [self.read]}

    @property
    def read(self):
        """What the component on the object's lane read; None when nothing reads that lane."""
        reader = 'tags' if self.lane == 'raw' else self.lane
        if reader not in self.pipeline.reads:
            return None
        if self.lane == 'text':
            return _text_decoder(_declared_charset(self.mime_type) or 'utf-8').decode(self.data, True)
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

    def client(self, **_):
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
        monkeypatch.setattr(task_data_mod, 'RocketRideClient', pipeline.client)
        app = FastAPI()
        app.state.server = SimpleNamespace(get_port=lambda: 1)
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
    from ai.web.server import WebServer

    server = WebServer.__new__(WebServer)
    server._authenticators = []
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
