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

"""Unit tests for CredentialsApi: the ``rrext_credentials`` subcommand each method sends and the shape it returns, as the TypeScript SDK's."""

import pytest

from rocketride.credentials import CredentialsApi

SUMMARY = {
    'id': 'row-1',
    'scope': 'user',
    'scopeId': 'user-1',
    'scopeName': 'Ada Lovelace',
    'type': 'qdrant',
    'name': 'prod-vectors',
    'origin': 'https://q.example.com',
    'status': 'active',
    'canEdit': True,
    'used': True,
    'scopes': {'collection': ['docs']},
}

RECORD = {
    **SUMMARY,
    'fields': {'url': 'https://q.example.com'},
    'createdAt': '2026-11-30T18:04:05Z',
    'updatedAt': '2026-11-30T18:04:05Z',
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
async def test_context_sends_the_context_subcommand_and_returns_who_the_person_is():
    context = {
        'user': {'id': 'user-1', 'name': 'Ada Lovelace'},
        'homeTeam': {'id': 'team-1', 'name': 'Builders'},
        'teamsAdministered': [],
        'workspace': {'id': 'org-1', 'name': 'Acme'},
        'workspaceAdmin': False,
    }
    fake = FakeClient(context)
    assert await CredentialsApi(fake).context() == context
    assert fake.calls == [('rrext_credentials', {'subcommand': 'context'})]


@pytest.mark.asyncio
async def test_types_sends_the_types_subcommand_and_unwraps_the_list_each_type_with_its_standard_name():
    kind = {
        'type': 'qdrant',
        'label': 'Qdrant',
        'standardName': 'Qdrant',
        'description': 'A Qdrant cluster',
        'fields': [{'name': 'apikey'}],
    }
    fake = FakeClient({'types': [kind]})
    assert await CredentialsApi(fake).types() == [kind]
    assert fake.calls == [('rrext_credentials', {'subcommand': 'types'})]
    assert await CredentialsApi(FakeClient({})).types() == []


@pytest.mark.asyncio
async def test_a_list_of_secret_field_names_refuses_one_bare_text():
    # A text is a sequence of its characters: each would be sent as a name
    fake = FakeClient(RECORD)
    with pytest.raises(TypeError, match='clear_secret_fields'):
        await CredentialsApi(fake).update('row-1', clear_secret_fields='sslkey')
    assert fake.calls == []


@pytest.mark.asyncio
async def test_every_list_of_names_refuses_a_mapping():
    # A dict iterated as a list drops its values: {'readPassword': False} would clear readPassword
    fake = FakeClient(RECORD)
    api = CredentialsApi(fake)
    with pytest.raises(TypeError, match='clear_secret_fields'):
        await api.update('row-1', clear_secret_fields={'readPassword': False})
    assert fake.calls == []


@pytest.mark.asyncio
async def test_create_sends_fields_and_secret_fields_apart_and_returns_the_summary():
    fake = FakeClient(SUMMARY)
    created = await CredentialsApi(fake).create(
        type='qdrant',
        scope='user',
        name='prod-vectors',
        fields={'url': 'https://q.example.com'},
        secret_fields={'apikey': 'k'},
    )
    assert created == SUMMARY
    assert fake.calls == [
        (
            'rrext_credentials',
            {
                'subcommand': 'create',
                'type': 'qdrant',
                'scope': 'user',
                'name': 'prod-vectors',
                'fields': {'url': 'https://q.example.com'},
                'secretFields': {'apikey': 'k'},
            },
        )
    ]


@pytest.mark.asyncio
async def test_create_sends_empty_fields_when_none_are_given_and_takes_no_origin():
    """A connection's origin comes from its type: create neither takes one nor sends one."""
    fake = FakeClient(SUMMARY)
    await CredentialsApi(fake).create(type='qdrant', scope='team', name='shared', secret_fields={'apikey': 'k'})
    assert fake.calls[0][1] == {
        'subcommand': 'create',
        'type': 'qdrant',
        'scope': 'team',
        'name': 'shared',
        'fields': {},
        'secretFields': {'apikey': 'k'},
    }
    with pytest.raises(TypeError):
        await CredentialsApi(fake).create(
            type='qdrant', scope='team', name='shared', secret_fields={'apikey': 'k'}, origin='https://q.example.com'
        )
    assert len(fake.calls) == 1


@pytest.mark.asyncio
async def test_create_names_the_team_only_when_one_is_given():
    fake = FakeClient(SUMMARY)
    await CredentialsApi(fake).create(
        type='qdrant', scope='team', team_id='team-2', name='shared', secret_fields={'apikey': 'k'}
    )
    assert fake.calls[0][1] == {
        'subcommand': 'create',
        'type': 'qdrant',
        'scope': 'team',
        'name': 'shared',
        'fields': {},
        'secretFields': {'apikey': 'k'},
        'teamId': 'team-2',
    }


@pytest.mark.asyncio
async def test_test_sends_the_credential_and_returns_the_result():
    result = {'ok': False, 'available': False, 'message': 'Testing is not available for qdrant yet'}
    fake = FakeClient(result)
    assert await CredentialsApi(fake).test('row-1') == result
    assert fake.calls == [('rrext_credentials', {'subcommand': 'test', 'credentialId': 'row-1'})]


@pytest.mark.asyncio
async def test_list_sends_no_filter_by_default_and_unwraps_the_list():
    fake = FakeClient({'credentials': [RECORD]})
    assert await CredentialsApi(fake).list() == [RECORD]
    assert fake.calls == [('rrext_credentials', {'subcommand': 'list'})]


@pytest.mark.asyncio
async def test_list_answers_per_connection_whether_it_is_the_one_its_name_finds_and_whether_the_caller_may_change_it():
    # A team's connection the caller has overridden with one of their own of the same name: not the one used
    overridden = {
        **RECORD,
        'id': 'row-3',
        'scope': 'team',
        'scopeId': 'team-1',
        'scopeName': 'Builders',
        'canEdit': False,
        'used': False,
    }
    listed = await CredentialsApi(FakeClient({'credentials': [RECORD, overridden]})).list()
    assert [(row['id'], row['used'], row['canEdit']) for row in listed] == [
        ('row-1', True, True),
        ('row-3', False, False),
    ]


@pytest.mark.asyncio
async def test_list_sends_only_the_filters_given_and_answers_an_empty_list_when_the_server_sends_none():
    fake = FakeClient({})
    assert await CredentialsApi(fake).list(type='qdrant', status='disabled') == []
    await CredentialsApi(fake).list(scope='team')
    assert [kwargs for _, kwargs in fake.calls] == [
        {'subcommand': 'list', 'type': 'qdrant', 'status': 'disabled'},
        {'subcommand': 'list', 'scope': 'team'},
    ]


@pytest.mark.asyncio
async def test_update_sends_the_credential_and_only_the_changes_given_and_returns_the_record():
    fake = FakeClient({**RECORD, 'status': 'disabled'})
    updated = await CredentialsApi(fake).update('row-1', status='disabled')
    assert updated['status'] == 'disabled'
    assert fake.calls == [
        ('rrext_credentials', {'subcommand': 'update', 'credentialId': 'row-1', 'status': 'disabled'})
    ]
    # A connection's origin comes from its type: update takes none
    with pytest.raises(TypeError):
        await CredentialsApi(fake).update('row-1', origin='')


@pytest.mark.asyncio
async def test_update_sends_a_rename_new_fields_and_new_secret_fields_apart_with_their_destination():
    fake = FakeClient(RECORD)
    await CredentialsApi(fake).update(
        'row-1',
        name='renamed',
        fields={'url': 'https://q2.example.com'},
        secret_fields={'apikey': 'k2'},
        destination={'url': 'https://q2.example.com'},
    )
    assert fake.calls[0][1] == {
        'subcommand': 'update',
        'credentialId': 'row-1',
        'name': 'renamed',
        'fields': {'url': 'https://q2.example.com'},
        'secretFields': {'apikey': 'k2'},
        'destination': {'url': 'https://q2.example.com'},
    }


@pytest.mark.asyncio
async def test_update_sends_what_the_connection_allows_from_now_beside_its_other_changes():
    # The map replaces the stored one whole
    fake = FakeClient(RECORD)
    await CredentialsApi(fake).update(
        'row-1', fields={'url': 'https://q2.example.com'}, scopes={'collection': ['docs', 'new']}
    )
    assert fake.calls[0][1] == {
        'subcommand': 'update',
        'credentialId': 'row-1',
        'fields': {'url': 'https://q2.example.com'},
        'scopes': {'collection': ['docs', 'new']},
    }


@pytest.mark.asyncio
async def test_update_sends_the_revision_the_editor_loaded():
    # The server refuses the save when the connection has been written since
    fake = FakeClient(RECORD)
    await CredentialsApi(fake).update('row-1', scopes={'collection': ['docs']}, revision='4')
    assert fake.calls[0][1] == {
        'subcommand': 'update',
        'credentialId': 'row-1',
        'scopes': {'collection': ['docs']},
        'revision': '4',
    }


@pytest.mark.asyncio
async def test_delete_sends_the_credential_and_returns_none():
    fake = FakeClient({'id': 'row-1'})
    assert await CredentialsApi(fake).delete('row-1') is None
    assert fake.calls == [('rrext_credentials', {'subcommand': 'delete', 'credentialId': 'row-1'})]
