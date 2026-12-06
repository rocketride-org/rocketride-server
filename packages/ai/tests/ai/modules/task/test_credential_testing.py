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

"""The node-test stand-in for the credential fetch answers as the server does (credential call design §7.1)."""

import pytest
from rocketlib import doors
from rocketlib.doors import DoorError

from ai.modules.task.credential_testing import FakeCredentials


def _fetch(type_name, **extra):
    """A fetch as a node's credentials() sends it over rocketlib's channel."""
    return doors._send('credential.get', {'node': 'store_1', 'type': type_name, 'scopes': [], **extra})


def test_a_fetch_is_answered_in_the_servers_shape_and_recorded():
    with FakeCredentials(
        {'qdrant': {'url': 'https://qdrant.test', 'apikey': 'test-key'}}, targets={'qdrant': ['docs']}
    ) as fake:
        body, data = _fetch('qdrant', fetchToken='t', correlationId='c')

    assert body == {
        'type': 'qdrant',
        'fields': {'url': 'https://qdrant.test', 'apikey': 'test-key'},
        'targets': ['docs'],
        'connection': 'fake-qdrant',
        'expires': None,
    }
    assert data is None
    assert fake.calls == [{'node': 'store_1', 'type': 'qdrant', 'scopes': [], 'correlationId': 'c'}]


def test_a_refusal_and_an_unknown_type_read_as_the_servers_text():
    with FakeCredentials({'qdrant': {'apikey': 'k'}}, refusals={'pinecone': 'keyring_unavailable'}):
        with pytest.raises(DoorError, match=r'^credential\.get: keyring_unavailable: '):
            _fetch('pinecone')
        with pytest.raises(DoorError, match=r'^credential\.get: unavailable: '):
            _fetch('weaviate')


def test_other_requests_go_to_the_channel_installed_before_and_it_is_put_back():
    seen = []

    def previous(command, arguments, data):
        seen.append(command)
        return {'ok': True}, None

    doors.setNodeChannel(previous)
    try:
        with FakeCredentials({'qdrant': {'apikey': 'k'}}):
            assert doors._send('state.get', {'key': 'x'}) == ({'ok': True}, None)
        assert doors._channel is previous
    finally:
        doors.setNodeChannel(None)
    assert seen == ['state.get']


def test_without_a_previous_channel_another_request_is_refused():
    doors.setNodeChannel(None)
    with FakeCredentials({}):
        with pytest.raises(DoorError, match='no data channel'):
            doors._send('state.get', {'key': 'x'})
    assert doors._channel is None


def test_a_test_gives_a_connection_id_to_stand_for_a_changed_row():
    with FakeCredentials({'qdrant': {'apikey': 'k'}}, connections={'qdrant': 'row-b'}):
        body, _ = _fetch('qdrant')

    assert body['connection'] == 'row-b'
