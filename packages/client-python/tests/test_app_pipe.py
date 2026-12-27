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

"""An app's own pipe, by reference (R252) — no server required.

``use(app=...)``, ``submit(app=...)`` and ``validate(app=...)`` send
``app: {appId, pipe, version}`` in place of a pipeline; the server loads the
pipe from that version of the app. The client sends all three or refuses
before any request: ``app`` is one of the exactly-one choices, no ``token``
or ``app_id`` rides beside it, and a missing member is said here. The
TypeScript client's ``tests/app-pipe.test.ts`` pins the same wire.
"""

import asyncio

import pytest

from rocketride.mixins.data import DataMixin
from rocketride.mixins.execution import ExecutionMixin
from rocketride.mixins.services import ServicesMixin

#: The app pipe every call names
APP = {'appId': 'store.viewer', 'pipe': 'pipelines/doc.pipe', 'version': 3}


class _Client(ExecutionMixin, DataMixin, ServicesMixin):
    """The execution and services verbs over a recorded request path; ``submit()`` sends through the data half's cancellable request."""

    TRACE_REQUEST = 0
    TRACE_SUCCESS = 1
    TRACE_ERROR = 2
    _on_trace = None

    def __init__(self) -> None:
        self.calls = []
        self._env = {'ROCKETRIDE_X': '1', 'OTHER': 'not sent'}

    async def call(self, command, **arguments):
        self.calls.append((command, arguments))
        return {'token': 'ctl-1'}

    def build_request(self, command, arguments=None, token=None):
        return {'type': 'request', 'command': command, 'arguments': dict(arguments or {}), 'token': token}

    async def request(self, message, timeout=None):
        self.calls.append((message['command'], message['arguments']))
        return {'success': True, 'body': {'token': 'ctl-1', 'resolved': '@me'}}

    @staticmethod
    def did_fail(response):
        return not response.get('success')

    def debug_message(self, message):
        return None


def _run(coro):
    return asyncio.run(coro)


def test_use_sends_app_in_place_of_a_pipeline():
    """The source rides as an argument (no pipeline to put it in) and the pipe names the task."""
    client = _Client()
    _run(client.use(app=APP, source='webhook_1', use_existing=True))
    [(command, arguments)] = client.calls
    assert command == 'execute'
    assert arguments['app'] == APP and 'pipeline' not in arguments
    assert (arguments['source'], arguments['useExisting'], arguments['name']) == ('webhook_1', True, 'doc')
    assert 'env' not in arguments


def test_submit_sends_app_as_its_fourth_exactly_one_choice():
    client = _Client()
    _run(client.submit(app=APP, data='hi'))
    [(command, arguments)] = client.calls
    assert command == 'rrext_submit'
    assert arguments['app'] == APP and 'pipeline' not in arguments and 'name' not in arguments
    assert 'env' not in arguments


def test_validate_sends_app_in_place_of_a_pipeline():
    client = _Client()
    result = _run(client.validate(app=APP))
    assert client.calls == [('rrext_validate', {'app': APP})]
    assert (result['errors'], result['warnings']) == ([], [])


def test_validate_sends_app_id_beside_a_pipeline_so_its_connections_are_keyed_in_the_apps_namespace():
    client = _Client()
    pipeline = {'schema': 2, 'components': [], 'project_id': 'p'}
    _run(client.validate(pipeline, app_id='store.viewer'))
    assert client.calls == [('rrext_validate', {'pipeline': pipeline, 'appId': 'store.viewer'})]
    # Without it, none is sent: the server keys under the session's developer id
    _run(client.validate(pipeline))
    assert 'appId' not in client.calls[1][1]


@pytest.mark.parametrize(
    'call, message',
    [
        (
            lambda c: c.use(app=APP, pipeline={'schema': 2, 'components': []}),
            'exactly one of pipeline, filepath or app',
        ),
        (lambda c: c.use(app=APP, filepath='x.pipe'), 'exactly one of pipeline, filepath or app'),
        (
            lambda c: c.use(pipeline={'schema': 2, 'components': [], 'project_id': 'p'}, filepath='x.pipe'),
            'exactly one of pipeline, filepath or app',
        ),
        (lambda c: c.use(app=APP, token='renamed'), 'takes no token'),
        (lambda c: c.use(app=APP, app_id='store.viewer'), 'takes no app_id'),
        (lambda c: c.submit(app=APP, name='acme.docBrain'), 'exactly one of name, pipeline, filepath or app'),
        (lambda c: c.submit(app=APP, app_id='store.viewer'), 'takes no app_id'),
        (lambda c: c.validate({'schema': 2, 'components': []}, app=APP), 'exactly one of pipeline or app'),
        (lambda c: c.validate(), 'exactly one of pipeline or app'),
        (lambda c: c.validate(app=APP, app_id='store.viewer'), 'takes no app_id'),
        (lambda c: c.use(app={'pipe': APP['pipe']}), "needs 'appId' and 'version'"),
        (lambda c: c.submit(app={'pipe': APP['pipe'], 'appId': APP['appId']}), "needs 'appId' and 'version'"),
        (lambda c: c.validate(app={**APP, 'version': True}), "needs 'appId' and 'version'"),
        (lambda c: c.use(app={**APP, 'pipe': ''}), "app['pipe'] is required"),
    ],
)
def test_app_is_refused_with_what_it_cannot_ride_with_before_any_request(call, message):
    client = _Client()
    with pytest.raises(ValueError, match=message.replace('[', r'\[').replace(']', r'\]')):
        _run(call(client))
    assert client.calls == []


def test_app_without_a_version_names_what_to_pass_and_claims_no_one_fills_it():
    """R300: a dev preview has no version, so the refusal says what to pass, as the TypeScript client's does."""
    client = _Client()
    with pytest.raises(ValueError) as refused:
        _run(client.use(app={'pipe': APP['pipe'], 'appId': APP['appId']}))
    message = str(refused.value)
    assert "pass the app's registry name (developerId.slug) and a deployed version the server serves you" in message
    assert 'a dev preview has no version unless the app names one' in message
    assert 'fills' not in message
    assert client.calls == []


def test_use_empty_pipeline_is_forwarded_to_server_matching_typescript():
    """Empty dict pipeline={} is treated as a supplied pipeline, not omitted."""
    client = _Client()
    _run(client.use(pipeline={}))
    assert client.calls == [('execute', {'args': [], 'pipeline': {}})]

    client_both = _Client()
    with pytest.raises(ValueError, match='exactly one of pipeline, filepath or app'):
        _run(client_both.use(pipeline={}, filepath='x.pipe'))
    assert client_both.calls == []

    client_none = _Client()
    with pytest.raises(ValueError, match='Pipeline configuration or file path is required'):
        _run(client_none.use())
    assert client_none.calls == []
