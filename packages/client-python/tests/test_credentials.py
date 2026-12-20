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
from rocketride.types.credentials import CredentialRecord

SUMMARY = {
    'id': 'row-1',
    'scope': 'user',
    'scopeId': 'user-1',
    'scopeName': 'Ada Lovelace',
    'type': 'qdrant',
    'name': 'prod-vectors',
    'origin': 'https://q.example.com',
    'status': 'active',
}

RECORD = {
    **SUMMARY,
    'fields': {'url': 'https://q.example.com'},
    'scopes': [],
    'createdAt': '2026-11-30T18:04:05Z',
    'updatedAt': '2026-11-30T18:04:05Z',
    'canEdit': True,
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
async def test_types_sends_the_types_subcommand_and_unwraps_the_list():
    kind = {'type': 'qdrant', 'label': 'Qdrant', 'description': 'A Qdrant cluster', 'fields': [{'name': 'apikey'}]}
    fake = FakeClient({'types': [kind]})
    assert await CredentialsApi(fake).types() == [kind]
    assert fake.calls == [('rrext_credentials', {'subcommand': 'types'})]
    assert await CredentialsApi(FakeClient({})).types() == []


@pytest.mark.asyncio
async def test_overview_sends_the_overview_subcommand_and_returns_the_servers_answer_unchanged():
    using = {
        'credentialId': 'row-1',
        'name': 'prod-vectors',
        'scope': 'user',
        'scopeId': 'user-1',
        'scopeName': 'Ada Lovelace',
    }
    use = {
        'agentKey': 'acme.docBrain',
        'agentName': 'Doc brain',
        'kind': 'agent',
        'nodeId': 'qdrant_1',
        'nodeTitle': 'Knowledge base',
        'type': 'qdrant',
        'scopes': ['invoices'],
        'using': using,
        'missing': [],
        'choice': None,
        'options': [
            {**using, 'selectable': True, 'isDefault': True, 'canEdit': True},
            {
                'credentialId': 'row-9',
                'name': 'team-vectors',
                'scope': 'team',
                'scopeId': 'team-1',
                'scopeName': 'Builders',
                'selectable': False,
                'isDefault': True,
                'note': 'your connection is used',
                'canEdit': False,
            },
        ],
    }
    overview = {
        'ctx': {
            'user': {'id': 'user-1', 'name': 'Ada Lovelace'},
            'homeTeam': {'id': 'team-1', 'name': 'Builders'},
            'teamsAdministered': [],
            'workspace': {'id': 'org-1', 'name': 'Acme'},
            'workspaceAdmin': False,
        },
        'connections': [{**RECORD, 'isDefault': True, 'usedBy': 1}],
        'uses': [use],
    }
    fake = FakeClient(overview)
    answered = await CredentialsApi(fake).overview()
    assert answered == overview
    assert fake.calls == [('rrext_credentials', {'subcommand': 'overview'})]
    # The server's own answer for the use, read as is: no ladder on the client
    assert answered['uses'][0]['using']['credentialId'] == 'row-1'


@pytest.mark.asyncio
async def test_use_sends_the_agent_the_node_and_the_connection_and_returns_the_stored_choice():
    fake = FakeClient({'agentKey': 'acme.docBrain', 'nodeId': 'qdrant_1', 'choice': 'row-2'})
    assert await CredentialsApi(fake).use('acme.docBrain', 'qdrant_1', 'row-2') == {
        'agentKey': 'acme.docBrain',
        'nodeId': 'qdrant_1',
        'choice': 'row-2',
    }
    assert fake.calls == [
        (
            'rrext_credentials',
            {'subcommand': 'use', 'agentKey': 'acme.docBrain', 'nodeId': 'qdrant_1', 'credentialId': 'row-2'},
        )
    ]


@pytest.mark.asyncio
async def test_use_sends_a_none_connection_to_clear_the_choice():
    fake = FakeClient({'agentKey': 'acme.docBrain', 'nodeId': 'qdrant_1', 'choice': None})
    assert (await CredentialsApi(fake).use('acme.docBrain', 'qdrant_1', None))['choice'] is None
    # The None is sent, not left out: it is what clears
    assert fake.calls[0][1] == {
        'subcommand': 'use',
        'agentKey': 'acme.docBrain',
        'nodeId': 'qdrant_1',
        'credentialId': None,
    }


@pytest.mark.asyncio
async def test_set_default_sends_the_credential_and_returns_the_record():
    fake = FakeClient({**RECORD, 'isDefault': True})
    made = await CredentialsApi(fake).set_default('row-1')
    assert made['isDefault'] is True
    assert fake.calls == [('rrext_credentials', {'subcommand': 'setDefault', 'credentialId': 'row-1'})]


def test_agents_and_choose_are_gone_overview_and_use_replace_them():
    assert not hasattr(CredentialsApi, 'agents')
    assert not hasattr(CredentialsApi, 'choose')


@pytest.mark.asyncio
async def test_allow_sends_the_credential_and_the_scopes_and_returns_the_record():
    fake = FakeClient({**RECORD, 'scopes': ['invoices']})
    allowed = await CredentialsApi(fake).allow('row-1', ['invoices'])
    assert allowed['scopes'] == ['invoices']
    assert fake.calls == [
        ('rrext_credentials', {'subcommand': 'allow', 'credentialId': 'row-1', 'scopes': ['invoices']})
    ]


@pytest.mark.asyncio
async def test_allow_refuses_one_bare_scope_text_rather_than_granting_each_of_its_characters():
    # A text is a sequence of its characters: 'logs-*' read as a list would grant 'l', 'o', 'g', 's', '-' and '*',
    # and '*' admits every target. It is refused before anything is sent; a list of the one pattern is granted as is
    fake = FakeClient({**RECORD, 'scopes': ['logs-*']})
    with pytest.raises(TypeError, match='scopes'):
        await CredentialsApi(fake).allow('row-1', 'logs-*')
    assert fake.calls == []

    await CredentialsApi(fake).allow('row-1', ['logs-*'])
    assert fake.calls == [('rrext_credentials', {'subcommand': 'allow', 'credentialId': 'row-1', 'scopes': ['logs-*']})]


@pytest.mark.asyncio
async def test_every_list_of_names_refuses_one_bare_text():
    # The same reading of a text as its characters, on every argument that takes a list of names
    fake = FakeClient(RECORD)
    api = CredentialsApi(fake)
    for call, argument in (
        (lambda: api.test('row-1', scopes='logs-*'), 'scopes'),
        (lambda: api.update('row-1', fields={'scopes': ['a']}, scopes_loaded='a*'), 'scopes_loaded'),
        (lambda: api.update('row-1', clear_secret_fields='sslkey'), 'clear_secret_fields'),
    ):
        with pytest.raises(TypeError, match=argument):
            await call()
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
async def test_create_answers_whether_the_new_connection_is_its_levels_default():
    """The first connection a level adds is its default with nothing stored: the create answer says so."""
    from rocketride.types.credentials import CredentialSummary

    assert 'isDefault' in CredentialSummary.__optional_keys__
    created = await CredentialsApi(FakeClient({**SUMMARY, 'isDefault': True})).create(
        type='qdrant', scope='user', name='prod-vectors', secret_fields={'apikey': 'k'}
    )
    assert created['isDefault'] is True


@pytest.mark.asyncio
async def test_a_save_answer_carries_its_warnings_unchanged():
    """A create or update the server saved with warnings hands them back as the server words them."""
    from rocketride.types.credentials import CredentialSummary

    # The member is declared, optional, on the summary both answers share (without it this fails)
    assert 'warnings' in CredentialSummary.__optional_keys__ and 'warnings' in CredentialRecord.__optional_keys__
    warnings = ['The custom endpoint is used and the region "eu" is not: requests go to the custom endpoint.']
    created = await CredentialsApi(FakeClient({**SUMMARY, 'warnings': warnings})).create(
        type='llamaparse', scope='user', name='parse-eu', fields={'region': 'eu'}, secret_fields={'apikey': 'k'}
    )
    assert created['warnings'] == warnings
    updated = await CredentialsApi(FakeClient({**RECORD, 'warnings': warnings})).update('row-1', name='parse-eu-2')
    assert updated['warnings'] == warnings
    # None said: no member, as the server answers it
    assert 'warnings' not in await CredentialsApi(FakeClient(RECORD)).update('row-1', name='x')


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
async def test_test_sends_the_targets_named_and_returns_each_targets_result():
    result = {
        'ok': False,
        'available': True,
        'message': 'failed: HTTP 404, NoSuchBucket',
        'results': [
            {'scope': 'docs', 'ok': False, 'status': 404, 'code': 'NoSuchBucket', 'message': 'HTTP 404, NoSuchBucket'}
        ],
    }
    fake = FakeClient(result)
    assert await CredentialsApi(fake).test('row-1', ('docs',)) == result
    assert fake.calls == [('rrext_credentials', {'subcommand': 'test', 'credentialId': 'row-1', 'scopes': ['docs']})]


@pytest.mark.asyncio
async def test_list_sends_no_filter_by_default_and_unwraps_the_list():
    fake = FakeClient({'credentials': [RECORD]})
    assert await CredentialsApi(fake).list() == [RECORD]
    assert fake.calls == [('rrext_credentials', {'subcommand': 'list'})]


@pytest.mark.asyncio
async def test_list_answers_why_a_credential_is_not_served_as_it_was_saved_beside_the_others():
    problem = 'This connection was saved with its own address, which OpenAI connections no longer take: create it again'
    unserved = {**RECORD, 'id': 'row-2', 'type': 'openai', 'problem': problem}
    fake = FakeClient({'credentials': [RECORD, unserved]})

    listed = await CredentialsApi(fake).list()

    assert [row.get('problem') for row in listed] == [None, problem]
    # Optional in the type: a credential the proxy serves as it was saved answers none
    assert 'problem' in CredentialRecord.__optional_keys__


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
async def test_update_sends_the_scopes_a_form_loaded_beside_those_it_saves():
    # R254: the server applies only this edit's removals and additions
    fake = FakeClient(RECORD)
    await CredentialsApi(fake).update(
        'row-1', fields={'url': 'https://q2.example.com', 'scopes': ['docs', 'new']}, scopes_loaded=('docs', 'old')
    )
    assert fake.calls[0][1] == {
        'subcommand': 'update',
        'credentialId': 'row-1',
        'fields': {'url': 'https://q2.example.com', 'scopes': ['docs', 'new']},
        'scopesLoaded': ['docs', 'old'],
    }


@pytest.mark.asyncio
async def test_delete_sends_the_credential_and_returns_none():
    fake = FakeClient({'id': 'row-1'})
    assert await CredentialsApi(fake).delete('row-1') is None
    assert fake.calls == [('rrext_credentials', {'subcommand': 'delete', 'credentialId': 'row-1'})]


def test_a_not_required_member_is_optional_on_every_supported_python():
    """
    A member marked NotRequired is an optional key, the rest required.

    Guards Python 3.10, the client's declared minimum: there, typing's TypedDict takes typing_extensions'
    NotRequired as a required key, so ``__optional_keys__`` came back empty. It passes on 3.11 and later
    either way. CredentialTargetResult is checked, and CredentialRecord, which inherits CredentialSummary.
    """
    from rocketride.types.credentials import CredentialRecord, CredentialTargetResult

    assert CredentialTargetResult.__optional_keys__ == {'scope', 'status', 'code', 'refusal', 'tier', 'pgvector'}
    assert CredentialTargetResult.__required_keys__ == {'ok', 'message'}
    assert CredentialRecord.__optional_keys__ == {
        # Whether it is its level's default for its type: every answer that carries a connection sets it
        'isDefault',
        'usedBy',
        'problem',
        'sendingTo',
        'warnings',
        # A get answer's held secret fields: their names, or that the server cannot say and why (never both)
        'secretFieldsHeld',
        'heldUnknown',
        'heldUnknownReason',
    }
    assert CredentialRecord.__required_keys__ == {
        'id',
        'scope',
        'scopeId',
        'scopeName',
        'type',
        'name',
        'origin',
        'status',
        'fields',
        'scopes',
        'createdAt',
        'updatedAt',
        'canEdit',
    }
