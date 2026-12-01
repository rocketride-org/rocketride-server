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

"""Unit tests for CredentialsApi: the request each method sends and the shape it returns, as the TypeScript SDK's."""

import pytest

from rocketride.credentials import CredentialsApi

SUMMARY = {
    'id': 'row-1',
    'scope': 'user',
    'scopeName': 'Ada Lovelace',
    'type': 'qdrant',
    'name': 'prod-vectors',
    'origin': 'https://q.example.com',
    'status': 'active',
}


class FakeClient:
    """Async fake whose ``call`` records the command and kwargs and answers a fixed body."""

    def __init__(self, body):
        self.body = body
        self.calls = []

    async def call(self, command, **kwargs):
        """Record the call and return the body."""
        self.calls.append((command, kwargs))
        return self.body


@pytest.mark.asyncio
async def test_usable_sends_the_type_and_unwraps_the_list():
    fake = FakeClient({'credentials': [SUMMARY]})
    assert await CredentialsApi(fake).usable('qdrant') == [SUMMARY]
    assert fake.calls == [('rrext_credentials_usable', {'type': 'qdrant'})]


@pytest.mark.asyncio
async def test_usable_answers_an_empty_list_when_the_server_sends_none():
    assert await CredentialsApi(FakeClient({})).usable('qdrant') == []


@pytest.mark.asyncio
async def test_state_sends_the_project_node_and_type_on_the_wire_names():
    state = {'nodeId': 'qdrant_1', 'type': 'qdrant', 'pickId': 'row-1', 'scopes': [], 'state': 'satisfied'}
    fake = FakeClient(state)
    assert await CredentialsApi(fake).state('docBrain', 'qdrant_1', 'qdrant') == state
    assert fake.calls == [
        ('rrext_credentials_state', {'projectId': 'docBrain', 'nodeId': 'qdrant_1', 'type': 'qdrant'})
    ]


@pytest.mark.asyncio
async def test_pick_sends_the_project_node_and_credential_and_returns_none():
    fake = FakeClient({'nodeId': 'qdrant_1', 'pickId': 'row-1'})
    assert await CredentialsApi(fake).pick('docBrain', 'qdrant_1', 'row-1') is None
    assert fake.calls == [
        ('rrext_credentials_pick', {'projectId': 'docBrain', 'nodeId': 'qdrant_1', 'credentialId': 'row-1'})
    ]


@pytest.mark.asyncio
async def test_create_sends_fields_and_secret_fields_apart_and_returns_the_summary():
    fake = FakeClient(SUMMARY)
    created = await CredentialsApi(fake).create(
        type='qdrant',
        scope='user',
        name='prod-vectors',
        fields={'qdrant.url': 'https://q.example.com'},
        secret_fields={'qdrant.apikey': 'k'},
    )
    assert created == SUMMARY
    assert fake.calls == [
        (
            'rrext_credentials_create',
            {
                'type': 'qdrant',
                'scope': 'user',
                'name': 'prod-vectors',
                'fields': {'qdrant.url': 'https://q.example.com'},
                'secretFields': {'qdrant.apikey': 'k'},
            },
        )
    ]


@pytest.mark.asyncio
async def test_create_sends_an_origin_only_when_one_is_given_and_empty_fields_when_none_are():
    fake = FakeClient(SUMMARY)
    await CredentialsApi(fake).create(
        type='qdrant', scope='team', name='shared', secret_fields={'qdrant.apikey': 'k'}, origin='https://q.example.com'
    )
    assert fake.calls[0][1] == {
        'type': 'qdrant',
        'scope': 'team',
        'name': 'shared',
        'fields': {},
        'secretFields': {'qdrant.apikey': 'k'},
        'origin': 'https://q.example.com',
    }


@pytest.mark.asyncio
async def test_test_sends_the_credential_and_returns_the_result():
    result = {'ok': False, 'available': False, 'message': 'Testing is not available for qdrant yet'}
    fake = FakeClient(result)
    assert await CredentialsApi(fake).test('row-1') == result
    assert fake.calls == [('rrext_credentials_test', {'credentialId': 'row-1'})]
