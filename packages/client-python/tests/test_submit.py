# MIT License
#
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""``submit()``: one-of arguments, inline versus streamed delivery, stamps (plan 3.1)."""

import asyncio

import pytest

from rocketride.core.constants import SUBMIT_INLINE_MAX
from rocketride.mixins import execution
from rocketride.mixins.data import DataMixin
from rocketride.mixins.execution import ExecutionMixin

# The token slot carries the control id (=control/<32 hex>); the address rides beside it.
STAMPS = {
    'token': '=control/1234abcd1234abcd1234abcd1234abcd',
    'address': 'acme.docBrain.webhook_1',
    'resolved': '@team',
    'converged': 'none',
    'ignored': [],
}


class _Client(ExecutionMixin, DataMixin):
    """
    ExecutionMixin over a recorded request path (``build_request``/``request``) and a recorded pipe send.

    The data half is the real one: ``submit()`` sends its one request through the data half's
    cancellable request (``_request_cancellable``), which reaches the recorded ``request`` here.
    """

    TRACE_REQUEST = 0
    TRACE_SUCCESS = 1
    TRACE_ERROR = 2
    _on_trace = None

    def __init__(self, fail: str = '') -> None:
        self.calls = []
        self.timeouts = []
        self.sent = []
        self.sent_params = []
        self.sent_levels = []
        self._env = {'ROCKETRIDE_TONE': 'dry', 'OTHER': 'x'}
        self._fail = fail
        self.fail_code = ''

    def build_request(self, command, arguments=None, token=None):
        return {'type': 'request', 'command': command, 'arguments': dict(arguments or {}), 'token': token}

    async def request(self, message, timeout=None):
        self.calls.append((message['command'], message['arguments']))
        self.timeouts.append(timeout)
        if self._fail:
            return {'success': False, 'message': self._fail, **({'code': self.fail_code} if self.fail_code else {})}
        arguments = message['arguments']
        return {'success': True, 'body': {**STAMPS, **({'answers': ['inline']} if 'data' in arguments else {})}}

    @staticmethod
    def did_fail(response):
        return not response.get('success')

    async def send(self, token, data, objinfo=None, mimetype=None, on_sse=None, params=None):
        self.sent.append((token, data, on_sse))
        self.sent_params.append(params)
        self.sent_levels.append(None)
        return {'answers': ['streamed']}

    async def _send_through_pipe(
        self, token, buffer, objinfo, mimetype, on_sse, params, pipeline_trace_level=None, signal=None
    ):
        self.sent.append((token, buffer, on_sse))
        self.sent_params.append(params)
        self.sent_levels.append(pipeline_trace_level)
        return {'answers': ['streamed']}


def _run(coro):
    return asyncio.run(coro)


def test_exactly_one_of_name_pipeline_or_filepath():
    client = _Client()
    with pytest.raises(ValueError):
        _run(client.submit())
    with pytest.raises(ValueError):
        _run(client.submit(name='acme.docBrain', pipeline={'schema': 2, 'components': []}))


def test_small_data_travels_inline_in_one_request():
    client = _Client()
    result = _run(client.submit(name='acme.docBrain', data='hi', threads=4))

    assert result['answers'] == ['inline'] and result['resolved'] == '@team'
    command, arguments = client.calls[0]
    assert command == 'rrext_submit' and arguments['data'] == b'hi' and arguments['threads'] == 4
    assert 'env' not in arguments  # a name call never sends the client's env
    assert client.sent == []


def test_on_sse_goes_inline_to_a_server_that_names_one_frame_requests():
    """The callback is registered under the request's number while it runs, and gone once it is answered."""

    class _Numbered(_Client):
        registered = None

        def build_request(self, command, arguments=None, token=None):
            return {**super().build_request(command, arguments, token), 'seq': 17}

        def _register_sse_request(self, seq, callback):
            self.registered = [('in', seq, callback)]

        def _unregister_sse_request(self, seq):
            self.registered.append(('out', seq))

    client = _Numbered()
    client._connect_result = {'serverFeatures': ['process']}

    async def on_sse(kind, body):
        return None

    result = _run(client.submit(name='acme.docBrain', data=b'0123456789', on_sse=on_sse))

    assert client.calls[0][1]['data'] == b'0123456789' and client.sent == []
    assert client.registered == [('in', 17, on_sse), ('out', 17)]
    assert result['answers'] == ['inline']


def test_on_sse_streams_to_a_server_that_names_no_such_feature():
    """An older server would send the inline request's events under no number this client knows."""
    client = _Client()

    async def on_sse(kind, body):
        return None

    result = _run(client.submit(name='acme.docBrain', data=b'0123456789', on_sse=on_sse))

    assert 'data' not in client.calls[0][1]
    assert client.sent == [(STAMPS['token'], b'0123456789', on_sse)]
    assert result['answers'] == ['streamed'] and result['resolved'] == '@team'


def test_over_the_inline_limit_streams(monkeypatch):
    monkeypatch.setattr(execution, 'SUBMIT_INLINE_MAX', 4)
    client = _Client()
    _run(client.submit(name='acme.docBrain', data=b'12345'))
    assert 'data' not in client.calls[0][1] and len(client.sent) == 1


def test_a_spec_call_sends_no_env_and_no_change_policy():
    """A spec call carries the spec and no env; there is no on_change (a changed spec is a new control)."""
    client = _Client()
    _run(client.submit(pipeline={'schema': 2, 'components': [], 'project_id': 'docBrain'}, pipeline_trace_level='full'))
    arguments = client.calls[0][1]
    assert arguments['pipelineTraceLevel'] == 'full' and 'onChange' not in arguments
    assert 'env' not in arguments  # the client's env is for its own connection only

    with pytest.raises(TypeError):
        _run(client.submit(pipeline={'schema': 2, 'components': [], 'project_id': 'docBrain'}, on_change='auto'))
    with pytest.raises(TypeError):
        _run(
            client.submit(pipeline={'schema': 2, 'components': [], 'project_id': 'docBrain'}, env={'ROCKETRIDE_A': 'a'})
        )


def test_a_streamed_payload_is_sent_on_the_control_id_the_server_answered():
    """The data path names the control by its id, the token slot of the stamps, not by the address."""
    client = _Client()
    _run(client.submit(name='acme.docBrain', data=b'0' * (SUBMIT_INLINE_MAX + 1)))
    assert client.sent[0][0] == STAMPS['token'] and client.sent[0][0] != STAMPS['address']


def test_an_old_server_says_submit_is_not_supported():
    client = _Client(fail='Unsupported command: rrext_submit')
    with pytest.raises(RuntimeError, match='does not support submit'):
        _run(client.submit(name='acme.docBrain'))


def test_a_refused_submit_raises_a_pipe_exception_with_the_servers_code():
    """A refusal keeps its code (SUBSCRIPTION_REQUIRED, OUT_OF_CREDITS, TASK_*): classify on code, not message."""
    from rocketride.core.exceptions import PipeException

    client = _Client(fail="'acme.docBrain' needs a subscription")
    client.fail_code = 'SUBSCRIPTION_REQUIRED'
    with pytest.raises(PipeException) as refused:
        _run(client.submit(name='acme.docBrain'))
    assert refused.value.code == 'SUBSCRIPTION_REQUIRED'
    assert isinstance(refused.value, RuntimeError) and 'needs a subscription' in str(refused.value)


def test_submit_has_no_timeout_on_either_side():
    """No ``timeout`` argument, no transport deadline: the request runs until the pipeline answers."""
    client = _Client()
    _run(client.submit(name='acme.docBrain', data=b'x'))
    assert 'timeout' not in client.calls[0][1] and client.timeouts == [None]

    with pytest.raises(TypeError):
        _run(client.submit(name='acme.docBrain', data=b'x', timeout=30))


def test_a_streamed_payload_is_sent_on_the_control_that_answered():
    """A rooted name rides unchanged; the data path names the control id the server answered with."""
    client = _Client()
    _run(client.submit(name='@Development/acme.docBrain', data=b'0' * (SUBMIT_INLINE_MAX + 1)))
    assert client.calls[0][1]['name'] == '@Development/acme.docBrain'
    assert [token for token, _data, _on_sse in client.sent] == [STAMPS['token']]


def test_the_retired_team_option_is_gone():
    """A rooted name names the rung (plan 11.1 B44); team= is no parameter of submit()."""
    client = _Client()
    with pytest.raises(TypeError):
        _run(client.submit(name='acme.docBrain', data=b'x', team='team-1'))
    assert client.calls == []


def test_params_ride_the_inline_request_and_the_streamed_send():
    """One door for per-call values: inline they ride the request, streamed they ride send(params=)."""
    client = _Client()
    _run(client.submit(name='acme.docBrain', data=b'x', params={'tone': 'dry'}))
    assert client.calls[0][1]['params'] == {'tone': 'dry'} and client.sent_params == []

    client = _Client()
    _run(client.submit(name='acme.docBrain', data=b'0' * (SUBMIT_INLINE_MAX + 1), params={'tone': 'dry'}))
    assert client.sent_params == [{'tone': 'dry'}]


def test_the_trace_level_rides_the_inline_request_and_the_streamed_pipes_open():
    """Inline it rides the request; streamed it binds the pipe the payload goes through, as pipe(pipeline_trace_level=) does."""
    client = _Client()
    _run(client.submit(name='acme.docBrain', data=b'x', pipeline_trace_level='full'))
    assert client.calls[0][1]['pipelineTraceLevel'] == 'full' and client.sent_levels == []

    client = _Client()
    _run(client.submit(name='acme.docBrain', data=b'0' * (SUBMIT_INLINE_MAX + 1), pipeline_trace_level='full'))
    assert client.sent_levels == ['full']


def test_the_trace_level_has_one_spelling():
    """Python public API is snake_case: the camel spelling is not a second accepted name."""
    client = _Client()
    with pytest.raises(TypeError):
        _run(client.submit(name='acme.docBrain', pipelineTraceLevel='full'))


# =============================================================================
# THE APP A SPEC IS RUN FOR (app_id, sent as appId)
# =============================================================================

APP = 'store.viewer'


class _UseClient(_Client):
    """The recorded client with the ``call`` path ``use()`` sends ``execute`` through."""

    async def call(self, command, **arguments):
        self.calls.append((command, arguments))
        if self._fail:
            raise RuntimeError(self._fail)
        return {**STAMPS, **({'appId': arguments['appId']} if 'appId' in arguments else {})}

    def debug_message(self, message):
        return None


def test_submit_sends_the_app_of_a_spec_call_as_appid():
    """snake_case in Python, ``appId`` on the wire; absent when the caller names no app."""
    client = _Client()
    _run(client.submit(pipeline={'schema': 2, 'project_id': 'docBrain', 'components': []}, data=b'x', app_id=APP))
    _run(client.submit(pipeline={'schema': 2, 'project_id': 'docBrain', 'components': []}, data=b'x'))

    assert client.calls[0][0] == 'rrext_submit' and client.calls[0][1]['appId'] == APP
    assert 'app_id' not in client.calls[0][1]
    assert 'appId' not in client.calls[1][1]


def test_submit_sends_an_explicit_app_on_a_name_call_as_given():
    """A name call's app is the server's to ignore (and to list in ``ignored``), like its threads."""
    client = _Client()
    _run(client.submit(name='acme.docBrain', data=b'x', app_id=APP))
    assert client.calls[0][1]['appId'] == APP


def test_the_app_has_one_spelling():
    """Python public API is snake_case: the wire spelling is not a second accepted name."""
    client = _Client()
    with pytest.raises(TypeError):
        _run(client.submit(name='acme.docBrain', appId=APP))
    with pytest.raises(TypeError):
        _run(_UseClient().use(pipeline={'schema': 2, 'project_id': 'docBrain', 'components': []}, appId=APP))


def test_a_malformed_app_keeps_the_servers_code_on_submit():
    """The server's refusal of an id that is not developerId.slug reaches the caller with its code."""
    client = _Client(fail="appId 'viewer' is not an app id: expected developerId.appSlug")
    client.fail_code = 'TASK_INVALID_ARGUMENT'
    with pytest.raises(RuntimeError) as refused:
        _run(
            client.submit(
                pipeline={'schema': 2, 'project_id': 'docBrain', 'components': []}, data=b'x', app_id='viewer'
            )
        )
    assert refused.value.code == 'TASK_INVALID_ARGUMENT'


def test_use_sends_the_app_as_appid_and_answers_with_the_stamp():
    """``use(app_id=...)`` rides ``execute`` as ``appId``; without it the request carries none."""
    client = _UseClient()
    started = _run(client.use(pipeline={'schema': 2, 'project_id': 'docBrain', 'components': []}, app_id=APP))
    plain = _run(client.use(pipeline={'schema': 2, 'project_id': 'docBrain', 'components': []}, use_existing=True))

    command, arguments = client.calls[0]
    assert command == 'execute' and arguments['appId'] == APP and 'app_id' not in arguments
    assert started['appId'] == APP
    assert 'appId' not in client.calls[1][1] and 'appId' not in plain


# =============================================================================
# THE APP A RUN WAS SENT FROM (sent_from, sent as sentFrom)
# =============================================================================


def test_use_submit_and_restart_send_the_app_a_run_was_sent_from_as_sentfrom():
    """snake_case in Python, ``sentFrom`` on the wire, apart from ``appId``; absent when none is passed."""
    spec = {'schema': 2, 'project_id': 'docBrain', 'components': []}
    used, submitted = _UseClient(), _Client()
    _run(used.use(pipeline=spec, sent_from=APP))
    _run(used.use(pipeline=spec))
    _run(submitted.submit(pipeline=spec, data=b'x', app_id='store.other', sent_from=APP))
    _run(submitted.submit(app={'appId': APP, 'pipe': 'p.pipe', 'version': 3}, data=b'x', sent_from=APP))
    _run(submitted.submit(pipeline=spec, data=b'x'))
    _run(
        submitted.restart(
            project_id='docBrain', source='webhook_1', pipeline=spec, token=STAMPS['token'], sent_from=APP
        )
    )
    _run(submitted.restart(project_id='docBrain', source='webhook_1', pipeline=spec, token=STAMPS['token']))

    assert [(command, arguments.get('sentFrom')) for command, arguments in used.calls] == [
        ('execute', APP),
        ('execute', None),
    ]
    assert [(command, arguments.get('sentFrom')) for command, arguments in submitted.calls] == [
        ('rrext_submit', APP),
        ('rrext_submit', APP),
        ('rrext_submit', None),
        ('restart', APP),
        ('restart', None),
    ]
    assert submitted.calls[0][1]['appId'] == 'store.other'
    for _command, arguments in used.calls + submitted.calls:
        assert 'sent_from' not in arguments
        assert arguments.get('sentFrom', APP) == APP
