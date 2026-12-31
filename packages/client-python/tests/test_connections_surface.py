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

"""
The connections surface of the SDK, as the TypeScript SDK's ``connections-surface.test.ts``.

A node names its connection in its config, and the name is found as the
caller's own, their home team's, then the organization's. ``client.credentials``
manages connections and nothing else; a refused run and a validation say, per
node, which connection it needs.
"""

import argparse
import importlib
import inspect
import json
import typing

import pytest

import rocketride.core as core
import rocketride.types as types
from rocketride.core.exceptions import CommandException, DAPException
from rocketride.credentials import CredentialsApi
from rocketride.types.credentials import CredentialSummary, CredentialTypeInfo

cli_common = importlib.import_module('rocketride.cli.utils.common')
cli_validate = importlib.import_module('rocketride.cli.commands.validate')
cli_main = importlib.import_module('rocketride.cli.main')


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
async def test_context_types_list_get_and_delete_send_their_sub_command_and_arguments():
    fake = FakeClient({})
    api = CredentialsApi(fake)
    await api.context()
    await api.types()
    await api.list(type='anthropic', scope='team', status='active')
    await api.get('row-1')
    await api.delete('row-1')
    assert fake.calls == [
        ('rrext_credentials', {'subcommand': 'context'}),
        ('rrext_credentials', {'subcommand': 'types'}),
        ('rrext_credentials', {'subcommand': 'list', 'type': 'anthropic', 'scope': 'team', 'status': 'active'}),
        ('rrext_credentials', {'subcommand': 'get', 'credentialId': 'row-1'}),
        ('rrext_credentials', {'subcommand': 'delete', 'credentialId': 'row-1'}),
    ]


#: What a connection allows: every choice of one setting, values and a pattern of another, a range of a third.
ALLOWED = {'model': '*', 'database': ['sales', 'logs-*'], 'size': {'min': 1, 'max': 8}}


@pytest.mark.asyncio
async def test_create_sends_what_the_connection_allows_as_its_map_by_setting_unchanged():
    fake = FakeClient({})
    await CredentialsApi(fake).create(
        type='mysql',
        scope='org',
        name='Sales DB',
        fields={'host': 'db'},
        secret_fields={'password': 'p'},
        scopes=ALLOWED,
    )
    assert fake.calls == [
        (
            'rrext_credentials',
            {
                'subcommand': 'create',
                'type': 'mysql',
                'scope': 'org',
                'name': 'Sales DB',
                'fields': {'host': 'db'},
                'secretFields': {'password': 'p'},
                'scopes': ALLOWED,
            },
        )
    ]


@pytest.mark.asyncio
async def test_update_sends_the_map_whole_and_takes_nothing_of_what_a_form_loaded():
    fake = FakeClient({})
    await CredentialsApi(fake).update('row-1', scopes=ALLOWED)
    assert fake.calls == [('rrext_credentials', {'subcommand': 'update', 'credentialId': 'row-1', 'scopes': ALLOWED})]
    assert 'scopes_loaded' not in inspect.signature(CredentialsApi.update).parameters


@pytest.mark.asyncio
async def test_a_listed_rows_scopes_map_and_a_types_scope_settings_are_handed_through():
    row = {'id': 'row-1', 'name': 'Sales DB', 'scopes': ALLOWED}
    kind = {
        'type': 'anthropic',
        'label': 'Anthropic',
        'scopes': [
            {
                'field': 'model',
                'kind': 'choice',
                'title': 'Model',
                'choices': [
                    {
                        'value': 'claude-haiku-4-5',
                        'title': 'Claude Haiku 4.5',
                        'service': 'llm_anthropic',
                        'serviceTitle': 'Anthropic',
                        'deprecated': True,
                    }
                ],
            },
            {'field': 'size', 'kind': 'number', 'title': 'Size', 'min': 1, 'max': 64},
        ],
    }
    api = CredentialsApi(FakeClient({'credentials': [row], 'types': [kind]}))
    assert [listed['scopes'] for listed in await api.list()] == [ALLOWED]
    assert [listed['scopes'] for listed in await api.types()] == [kind['scopes']]


def test_what_a_connection_allows_is_a_map_by_setting_on_every_answer():
    from rocketride.types.credentials import CredentialRecord

    assert 'scopes' in CredentialSummary.__required_keys__
    for shape in (CredentialSummary, CredentialRecord):
        assert typing.get_origin(typing.get_type_hints(shape).get('scopes')) is dict


def test_a_type_describes_the_settings_a_connection_narrows_and_has_no_scope_patterns():
    keys = CredentialTypeInfo.__required_keys__ | CredentialTypeInfo.__optional_keys__
    assert 'scopePatterns' not in keys
    assert 'scopes' in CredentialTypeInfo.__optional_keys__
    setting = typing.get_args(typing.get_type_hints(CredentialTypeInfo)['scopes'])[0]
    assert setting.__required_keys__ == {'field', 'kind', 'title'}
    # A choice some service also takes a typed value for, and a text setting that is one URL path segment, say so
    assert setting.__optional_keys__ == {'choices', 'min', 'max', 'segment', 'typed'}
    assert {key: typing.get_type_hints(setting)[key] for key in ('segment', 'typed')} == {
        'segment': bool,
        'typed': bool,
    }
    choice = typing.get_args(typing.get_type_hints(setting)['choices'])[0]
    assert choice.__required_keys__ == {'value', 'title', 'service', 'serviceTitle'}
    # The kind of node its service is (its catalog class), which names its group on the connection screen
    assert choice.__optional_keys__ == {'deprecated', 'serviceKind'}
    assert typing.get_type_hints(choice)['serviceKind'] is str


@pytest.mark.asyncio
async def test_test_sends_the_connection_alone():
    fake = FakeClient({'ok': False, 'available': False})
    try:
        await CredentialsApi(fake).test('row-1', ['docs'], 'store_postgres')
    except TypeError:
        pass
    assert fake.calls in ([], [('rrext_credentials', {'subcommand': 'test', 'credentialId': 'row-1'})])
    await CredentialsApi(fake).test('row-1')
    assert fake.calls[-1] == ('rrext_credentials', {'subcommand': 'test', 'credentialId': 'row-1'})
    assert list(typing.get_type_hints(CredentialsApi.test)) == ['credential_id', 'return']


def test_client_credentials_has_no_overview_use_set_default_or_allow():
    assert [name for name in ('overview', 'use', 'set_default', 'allow') if hasattr(CredentialsApi, name)] == []


def test_the_sdk_exports_no_agent_connections_section():
    assert [name for name in ('agent_connections_section',) if hasattr(core, name) or name in core.__all__] == []
    exceptions = importlib.import_module('rocketride.core.exceptions')
    assert not hasattr(exceptions, 'agent_connections_section')
    # The landing stays
    assert core.CONNECTIONS_LANDING_SECTION == 'agent-connections:agents'


def test_no_type_only_the_choices_and_defaults_used_is_exported():
    removed = (
        'CredentialUseKind',
        'CredentialUsing',
        'CredentialUseOption',
        'CredentialUse',
        'CredentialsOverview',
        'CredentialUseChoice',
    )
    credentials = importlib.import_module('rocketride.types.credentials')
    assert [name for name in removed if hasattr(types, name) or hasattr(credentials, name)] == []
    assert [name for name in removed if name in types.__all__] == []


def test_a_connection_says_whether_it_is_the_one_its_name_finds_and_whether_the_caller_may_change_it():
    from rocketride.types.credentials import CredentialRecord

    keys = CredentialSummary.__required_keys__ | CredentialSummary.__optional_keys__
    assert {'used', 'canEdit'} <= CredentialSummary.__required_keys__
    assert 'isDefault' not in keys
    assert 'usedBy' not in CredentialRecord.__required_keys__ | CredentialRecord.__optional_keys__


def test_a_type_names_its_standard_name_or_none_when_its_label_holds_no_name():
    assert 'standardName' in CredentialTypeInfo.__required_keys__
    assert typing.get_type_hints(CredentialTypeInfo)['standardName'] == typing.Optional[str]


MISSING = [
    {
        'node': 'llm_1',
        'title': 'Support assistant',
        'type': 'anthropic',
        'label': 'Anthropic',
        'reason': 'no_connection_name',
        'text': 'names no connection',
    },
    {
        'node': 'db_1',
        'title': 'MySQL',
        'type': 'mysql',
        'label': 'MySQL',
        'name': 'Sales DB',
        'reason': 'connection_disabled',
        'level': 'team',
        'text': "Sales DB (your team's) is disabled",
    },
    {
        'node': 'db_2',
        'title': 'Sales reports',
        'type': 'mysql',
        'label': 'MySQL',
        'name': 'Sales DB',
        'reason': 'not_allowed',
        'level': 'user',
        'credentialId': 'row-1',
        'scopes': [{'field': 'database', 'value': 'hr'}],
        'text': 'Sales DB (yours) does not allow hr',
    },
]


def test_a_task_auth_required_refusal_exposes_each_entry_with_its_label_name_reason_and_level_and_no_pipeline_key():
    e = CommandException(
        {
            'message': 'refused',
            'code': 'TASK_AUTH_REQUIRED',
            'missing': MISSING,
            'authUrl': 'https://h/?settings=agent-connections%3Aagents',
            'pipelineKey': 'dev:p',
        }
    )
    assert e.missing == tuple(MISSING)
    assert e.authUrl == 'https://h/?settings=agent-connections%3Aagents'
    assert not hasattr(e, 'pipelineKey')


def test_an_entry_that_is_not_the_shape_is_dropped_and_a_level_that_is_not_one_with_it():
    e = DAPException(
        {
            'message': 'refused',
            'missing': [
                {'node': 'a', 'type': 'mysql', 'reason': 'name_not_found', 'text': 'x'},
                {
                    'node': 'b',
                    'type': 'mysql',
                    'label': 'MySQL',
                    'name': 7,
                    'reason': 'name_not_found',
                    'level': 'galaxy',
                    'text': 'no MySQL connection called "B" is available to you',
                },
            ],
        }
    )
    assert e.missing == (
        {
            'node': 'b',
            'type': 'mysql',
            'label': 'MySQL',
            'reason': 'name_not_found',
            'text': 'no MySQL connection called "B" is available to you',
        },
    )


def test_each_scope_shortfall_that_names_its_setting_is_kept_with_its_value_as_given_and_any_other_dropped():
    e = DAPException(
        {
            'message': 'refused',
            'missing': [
                {
                    'node': 'db_2',
                    'type': 'mysql',
                    'label': 'MySQL',
                    'name': 'Sales DB',
                    'reason': 'not_allowed',
                    'scopes': [
                        {'field': 'database', 'value': 'hr'},
                        'write',
                        {'field': 7, 'value': 'x'},
                        {'value': 'x'},
                        None,
                        {'field': 'size', 'value': None},
                        {'field': 'buckets', 'value': ['a', 'b']},
                    ],
                    'text': 'Sales DB (yours) does not allow hr',
                }
            ],
        }
    )
    assert e.missing[0]['scopes'] == [
        {'field': 'database', 'value': 'hr'},
        {'field': 'size', 'value': None},
        {'field': 'buckets', 'value': ['a', 'b']},
    ]


def test_a_refusal_and_a_validation_name_each_shortfall_by_its_setting_and_value():
    from rocketride.core.exceptions import MissingCredential

    for hint in (
        typing.get_type_hints(MissingCredential)['scopes'],
        typing.get_type_hints(types.CREDENTIAL_BINDING)['missing'],
    ):
        shortfall = typing.get_args(hint)[0]
        assert getattr(shortfall, '__required_keys__', set()) == {'field', 'value'}


def test_a_nodes_credentials_block_names_each_scoped_setting_and_no_fixed_scope_name():
    entry = typing.get_args(typing.get_type_hints(types.SERVICE_CREDENTIALS)['scopes'])[0]
    assert getattr(entry, '__required_keys__', set()) == {'field'}
    # A setting whose value is one URL path segment says so
    assert getattr(entry, '__optional_keys__', set()) == {'segment'}


def test_the_reason_codes_are_the_eight_of_a_refusal_and_a_validation():
    eight = {
        'no_connection_name',
        'name_not_found',
        'connection_disabled',
        'sign_in_needed',
        'not_allowed',
        'connection_mismatch',
        'no_keyring',
        'unavailable',
    }
    assert set(typing.get_args(types.CREDENTIAL_BINDING_REASON)) == eight


def test_a_validation_entry_names_the_node_its_label_and_the_name_it_gives():
    keys = types.CREDENTIAL_BINDING.__required_keys__ | types.CREDENTIAL_BINDING.__optional_keys__
    assert {'node', 'type', 'label', 'name', 'status'} <= keys
    assert not {'id', 'provider'} & keys


def test_a_submit_results_connections_are_optional():
    """``credentials`` is absent for a run with no credentialed node, and no other member is required."""
    from rocketride.types.pipeline import SUBMIT_RESULT

    assert 'credentials' in SUBMIT_RESULT.__optional_keys__
    assert SUBMIT_RESULT.__required_keys__ == frozenset()


def test_the_start_result_names_the_connection_each_node_uses():
    from rocketride.types.pipeline import SUBMIT_RESULT

    hint = typing.get_type_hints(SUBMIT_RESULT)['credentials']
    value = typing.get_args(hint)[1]
    assert getattr(value, '__required_keys__', set()) == {'id', 'name', 'level'}


@pytest.mark.asyncio
async def test_a_refused_start_prints_each_missing_entrys_sentence_by_its_node(capsys):
    refused = CommandException(
        {
            'message': 'The pipeline cannot start',
            'code': 'TASK_AUTH_REQUIRED',
            'missing': [
                {
                    'node': 'llm_1',
                    'type': 'anthropic',
                    'label': 'Anthropic',
                    'reason': 'no_connection_name',
                    'text': 'names no connection',
                },
                {
                    'node': 'db_1',
                    'type': 'mysql',
                    'label': 'MySQL',
                    'name': 'Sales DB',
                    'reason': 'name_not_found',
                    'text': 'no MySQL connection called "Sales DB" is available to you',
                },
            ],
        }
    )

    async def action(out):
        raise refused

    code = await cli_common.run_cli_command(argparse.Namespace(json=None, uri=None), action)
    assert code == 1
    assert capsys.readouterr().err.splitlines() == [
        'Error: The pipeline cannot start',
        '  llm_1: names no connection',
        '  db_1: no MySQL connection called "Sales DB" is available to you',
    ]


class _ValidatingClient:
    """A connected client whose ``validate`` answers one fixed result."""

    def __init__(self, result):
        self.result = result

    async def connect(self):
        """Nothing to connect."""

    async def disconnect(self):
        """Nothing to disconnect."""

    async def validate(self, pipeline, *, source=None):
        """Answer the fixed result."""
        return self.result


@pytest.mark.asyncio
async def test_validate_prints_each_nodes_connection_sentence(monkeypatch, capsys, tmp_path):
    pipe = tmp_path / 'connections.pipe'
    pipe.write_text(
        json.dumps(
            {
                'schema': 2,
                'project_id': 'p',
                'source': 'webhook_1',
                'components': [{'id': 'webhook_1', 'provider': 'webhook', 'config': {}}],
            }
        ),
        encoding='utf-8',
    )
    result = {
        'errors': [],
        'warnings': [],
        'credentials': [
            {
                'node': 'llm_1',
                'type': 'anthropic',
                'label': 'Anthropic',
                'name': 'Anthropic',
                'status': 'bound',
                'level': 'org',
                'connection': {'id': 'row-1', 'name': 'Anthropic'},
            },
            {
                'node': 'db_1',
                'type': 'mysql',
                'label': 'MySQL',
                'name': None,
                'status': 'unbound',
                'reason': 'no_connection_name',
                'message': 'names no connection',
            },
        ],
    }
    client = _ValidatingClient(result)

    async def fake_connect_client(uri, apikey='', on_event=None):
        cli_common._active_clients.append(client)
        return client

    monkeypatch.setattr(cli_validate, 'connect_client', fake_connect_client)
    args = cli_main.setup_parser().parse_args(['validate', str(pipe)])
    assert await cli_main._dispatch(args) == 0
    out = capsys.readouterr().out.splitlines()
    assert '    connection: db_1: names no connection' in out
    assert [line for line in out if 'llm_1' in line] == []
