# Copyright 2026 Aparavi Software AG. MIT License.
import asyncio
import dataclasses
import json
from types import SimpleNamespace

import pytest

from ai.modules.mcp import credentials as creds

# A service definition as `getServices` emitted it while nodes still named an
# account variable: each setting carries an "env" member. The catalog reads
# neither member: only the "secret" flag makes a setting a credential, and no
# variable name or placeholder may ride in anything it answers.
DEFINITIONS = {
    'store_qdrant': {
        'title': 'Qdrant',
        'documentation': 'https://qdrant.tech/documentation/',
        'properties': [
            {
                'name': 'url',
                'title': 'Cluster URL',
                'type': 'string',
                'env': 'ROCKETRIDE_QDRANT_URL',
            },
            {
                'name': 'apikey',
                'title': 'API key',
                'type': 'string',
                'secret': True,
                'env': 'ROCKETRIDE_QDRANT_APIKEY',
            },
        ],
    },
}


def _spec():
    return creds.catalog_from_definitions(DEFINITIONS)['store_qdrant']


def _replies(spec, state):
    """Everything the catalog answers about one node, as one JSON text: its entry, state, readiness and setup."""
    return json.dumps(
        {
            'entry': dataclasses.asdict(spec),
            'state': state,
            'described': creds.describe_state(spec, state),
            'setup': creds.setup_block(spec, state),
        }
    )


# ==== Nodes that take their secret in their own setting ======================


def test_a_secret_only_node_is_listed_set_on_the_node_by_title_and_path():
    spec = _spec()

    assert spec.connection is None
    # Only the secret setting is a credential; the env-carrying plain setting is not
    assert spec.fields == (creds.CredField(path='apikey', title='API key', required=True),)
    state = creds.evaluate(spec)
    assert state == {'status': creds.SET_ON_NODE}
    assert creds.SET_ON_NODE == 'set on the node'
    assert creds.describe_state(spec, state) == {
        'status': 'set on the node',
        'setup': {
            'settings': [{'title': 'API key', 'path': 'apikey', 'required': True}],
            'how': creds.SECRET_SETUP_HOW,
            'docs': 'https://qdrant.tech/documentation/',
        },
    }


def test_the_setup_of_a_secret_only_node_says_the_secret_is_written_on_the_node():
    how = creds.setup_block(_spec())['how']

    assert 'own setting' in how
    assert 'stored with the pipeline' in how
    # Not a connection node: nothing tells the caller to add or ask for a connection
    assert 'connection' not in how.lower()
    assert 'variable' not in how.lower()


def test_no_catalog_reply_holds_a_placeholder_a_variable_name_or_a_value():
    # The definition names an account variable on both settings; nothing the
    # catalog answers may repeat it, wire it as ${NAME}, or hold a value
    spec = _spec()

    reply = _replies(spec, creds.evaluate(spec))

    assert '${' not in reply
    assert 'ROCKETRIDE_' not in reply
    for gone in ('wiring', 'missing', 'candidates', 'variables', 'suggests', 'env_error'):
        assert f'"{gone}"' not in reply, gone


def test_a_secret_only_node_is_never_configured_whatever_connections_say():
    # The catalog cannot see a pipeline's settings, so no read makes it configured
    connections = creds.Connections(served=frozenset({'qdrant'}), usable={'qdrant': ()})

    for state in (creds.evaluate(_spec()), creds.evaluate(_spec(), connections)):
        assert state['status'] == creds.SET_ON_NODE
        assert state['status'] != 'configured'


@pytest.mark.parametrize(
    'properties',
    [
        [{'name': 'theme', 'type': 'string'}],
        # A setting naming an account variable is not a credential by that alone
        [{'name': 'url', 'type': 'string', 'env': 'ROCKETRIDE_THING_URL'}],
        # Only a secret flag of true marks a secret
        [{'name': 'token', 'type': 'string', 'secret': False}],
        [{'name': 'token', 'type': 'string', 'secret': 'true'}],
        [],
    ],
    ids=['plain', 'env_only', 'secret_false', 'secret_string', 'none'],
)
def test_a_node_with_neither_a_block_nor_a_secret_is_not_listed(properties):
    """A node with no credential needs no setup, so it must not show up as an integration."""
    catalog = creds.catalog_from_definitions({'tool_chartjs': {'title': 'Chart.js', 'properties': properties}})

    assert catalog == {}


def test_the_same_node_with_a_credentials_block_added_lists_as_a_connection_node():
    # A node that gains a block moves to the connection shape with nothing else changed
    definition = {**DEFINITIONS['store_qdrant'], 'credentials': {'type': 'qdrant', 'label': 'Qdrant'}}
    spec = creds.catalog_from_definitions({'store_qdrant': definition})['store_qdrant']

    assert spec.connection == 'qdrant'
    assert spec.connection_label == 'Qdrant'
    # Its key is the connection's: its own secret setting is not listed
    assert spec.fields == ()
    described = creds.describe_state(spec, creds.evaluate(spec))
    assert described['status'] == creds.UNCONFIRMED
    assert described['connection'] == 'qdrant'
    assert 'Settings > Agent Connections' in described['setup']['how']
    assert 'settings' not in described['setup']
    assert '${' not in json.dumps(described)


def test_secrets_found_inside_enum_branch_group_and_array():
    """Secrets are collected wherever the author put them: an enum branch
    (one auth mode needs a token, another does not), a group, or an array
    item. A flat scan of top-level properties alone would miss all three.
    """
    catalog = creds.catalog_from_definitions(
        {
            'tool_thing': {
                'title': 'Thing',
                'properties': [
                    {
                        'name': 'authType',
                        'type': 'string',
                        'enum': {
                            'cloud': {
                                'title': 'Cloud',
                                'properties': [
                                    {'name': 'pat', 'path': 'cloud.pat', 'title': 'Access token', 'secret': True}
                                ],
                            },
                            'local': {'title': 'Local', 'properties': [{'name': 'endpoint'}]},
                        },
                    },
                    {
                        'name': 'advanced',
                        'properties': [
                            {'name': 'seed', 'path': 'advanced.seed', 'env': 'ROCKETRIDE_THING_SEED'},
                            {'name': 'signingKey', 'path': 'advanced.signingKey', 'secret': True},
                        ],
                    },
                    {
                        'name': 'hosts',
                        'type': 'array',
                        'item': {'name': 'hostKey', 'secret': True},
                    },
                ],
            }
        }
    )
    fields = catalog['tool_thing'].fields
    # A nested leaf is reported at the `path` the schema stamps on it - that is
    # where the node's config holds it - while a leaf without one (the array
    # item) falls back to its bare name; a leaf without a title is named by its name
    assert [(f.path, f.title) for f in fields] == [
        ('cloud.pat', 'Access token'),
        ('advanced.signingKey', 'signingKey'),
        ('hostKey', 'hostKey'),
    ]


def test_a_leaf_with_a_non_string_name_or_path_is_left_out_not_fatal():
    out = []
    creds._walk_properties(
        [
            {'name': 'ok', 'path': 'ok', 'secret': True},
            {'name': 'bad_path', 'path': 7, 'secret': True},
            {'name': ['bad_name'], 'path': 'bad_name', 'secret': True},
            {'name': '', 'path': 'empty_name', 'secret': True},
            {'name': 'group', 'properties': [{'name': 'inner', 'path': 'group.inner', 'secret': True}]},
        ],
        out,
    )
    assert [f.path for f in out] == ['ok', 'group.inner']


@pytest.mark.parametrize(
    'required_setting', [{}, {'required': True}, {'required': False}], ids=['omitted', 'true', 'false']
)
def test_array_row_secret_is_described_but_never_required(required_setting):
    """A secret the node reads inside list rows (an array item's property) is
    described so the setting is discoverable, but never required: the node
    reads it in each row. The item's own `required` cannot override this.
    """
    definitions = {
        'tool_x': {
            'title': 'X',
            'properties': [
                {'name': 'token', 'title': 'Token', 'secret': True},
                {
                    'name': 'rows',
                    'type': 'array',
                    'item': {
                        'type': 'object',
                        'properties': [
                            {
                                'name': 'rowValue',
                                'path': 'rows.rowValue',
                                'title': 'Row value',
                                'secret': True,
                                **required_setting,
                            }
                        ],
                    },
                },
            ],
        }
    }
    spec = creds.catalog_from_definitions(definitions)['tool_x']

    assert creds.setup_block(spec)['settings'] == [
        {'title': 'Token', 'path': 'token', 'required': True},
        {'title': 'Row value', 'path': 'rows.rowValue', 'required': False},
    ]
    assert creds.evaluate(spec)['status'] == creds.SET_ON_NODE


def test_a_node_whose_only_secret_is_in_an_array_row_is_still_listed():
    definitions = {
        'tool_x': {
            'title': 'X',
            'properties': [{'name': 'rows', 'type': 'array', 'item': {'name': 'rowKey', 'secret': True}}],
        }
    }

    spec = creds.catalog_from_definitions(definitions)['tool_x']

    assert creds.setup_block(spec)['settings'] == [{'title': 'rowKey', 'path': 'rowKey', 'required': False}]


# --- nodes that run on a keyring connection (Agent Connections) -------------

# Definitions as the engine resolves them: the `credentials` block is the type
# it names (label, fields, auth templates) with the node's scopes as authored.
# Neither node has a secret setting of its own: its block alone lists it.
CONNECTION_DEFINITIONS = {
    'llm_openai': {
        'title': 'OpenAI',
        'documentation': 'https://platform.openai.com/docs',
        'properties': [{'name': 'model', 'type': 'string'}],
        'credentials': {
            'type': 'openai',
            'label': 'OpenAI',
            'description': 'The OpenAI API, with an API key.',
            'properties': [{'name': 'apikey', 'path': 'apikey', 'secret': True}],
            'auth': [{'type': 'header', 'name': 'authorization', 'value': 'Bearer $apikey'}],
        },
    },
    'store_qdrant': {
        'title': 'Qdrant',
        'credentials': {'type': 'qdrant', 'label': 'Qdrant', 'scopes': [{'field': 'collection'}]},
    },
}

#: Values that must never reach a reply: a connection record's own fields.
SECRET_SENTINELS = ('sk-never-sent', 'https://private.example', 'internal-collection', 'org-owner-id', 'team-home-id')

#: The caller's home team, as credentials.context answers it.
HOME_TEAM = 'team-home-id'


def _record(id_, name, scope, status='active', **extra):
    """A credentials.list record, its non-secret fields carrying values a reply must not repeat.

    A team record is the caller's home team's unless ``scopeId`` says otherwise.
    """
    return {
        'id': id_,
        'name': name,
        'scope': scope,
        'scopeId': HOME_TEAM if scope == 'team' else 'org-owner-id',
        'scopeName': 'Acme',
        'type': 'openai',
        'origin': 'https://private.example',
        'status': status,
        'fields': {'url': 'https://private.example', 'apikey': 'sk-never-sent'},
        'scopes': ['internal-collection'],
        'canEdit': True,
        **extra,
    }


class _Keyring:
    """The caller's SDK client: ``credentials.types``, ``.list`` and ``.context`` answer from fixed data.

    ``types`` is a tuple or list of type names to serve, an exception to
    raise, or any other value, answered as given (a malformed answer).
    ``records`` is every record the unfiltered list answers, or an exception
    to raise; ``context`` likewise for credentials.context.
    """

    def __init__(self, types=('openai', 'qdrant'), records=None, context=None):
        self.types = types
        self.records = records if records is not None else []
        self.context = context if context is not None else {'homeTeam': {'id': HOME_TEAM, 'name': 'Home'}}
        self.list_calls = 0
        self.context_calls = 0

    @property
    def credentials(self):
        # Looked up per call, so a test that replaces one of the methods below is honored.
        return SimpleNamespace(
            types=lambda: self.credential_types(),
            list=lambda: self.credential_list(),
            context=lambda: self.credential_context(),
        )

    async def credential_types(self):
        if isinstance(self.types, Exception):
            raise self.types
        if not isinstance(self.types, (tuple, list)):
            return self.types
        return [{'type': kind, 'label': kind.title()} for kind in self.types]

    async def credential_list(self):
        self.list_calls += 1
        if isinstance(self.records, Exception):
            raise self.records
        return self.records

    async def credential_context(self):
        self.context_calls += 1
        if isinstance(self.context, Exception):
            raise self.context
        return self.context


def _connection_spec(name='llm_openai'):
    return creds.catalog_from_definitions(CONNECTION_DEFINITIONS)[name]


def test_a_credentials_block_makes_an_integration_with_its_type_and_scopes():
    catalog = creds.catalog_from_definitions(CONNECTION_DEFINITIONS)

    assert sorted(catalog) == ['llm_openai', 'store_qdrant']
    assert catalog['llm_openai'].connection == 'openai'
    assert catalog['llm_openai'].connection_label == 'OpenAI'
    assert catalog['llm_openai'].scopes == ()
    assert catalog['llm_openai'].fields == ()
    assert catalog['store_qdrant'].connection == 'qdrant'
    assert catalog['store_qdrant'].scopes == ({'field': 'collection'},)


def test_an_authored_block_without_a_label_falls_back_to_the_type():
    catalog = creds.catalog_from_definitions({'llm_x': {'title': 'X', 'credentials': {'type': 'xai'}}})

    assert catalog['llm_x'].connection_label == 'xai'


@pytest.mark.parametrize('block', [None, 'openai', {}, {'type': ''}, {'type': 7}])
def test_a_block_naming_no_type_is_not_a_connection(block):
    catalog = creds.catalog_from_definitions({'llm_x': {'title': 'X', 'credentials': block}})

    assert catalog == {}


async def test_one_own_home_team_or_org_connection_is_connected():
    for scope in ('user', 'team', 'org'):
        keyring = _Keyring(records=[_record('c1', 'Shared key', scope)])
        connections = await creds.fetch_connections(keyring, ['openai'])

        state = creds.evaluate(_connection_spec(), connections)

        assert state['status'] == creds.CONNECTED, scope
        assert state['connections'] == [{'id': 'c1', 'name': 'Shared key', 'level': scope}]


async def test_no_usable_connection_is_available():
    # A disabled connection and one the proxy will not serve cannot run the node
    records = [_record('c1', 'Off', 'user', status='disabled'), _record('c2', 'Broken', 'org', problem='bad origin')]
    keyring = _Keyring(records=records)
    connections = await creds.fetch_connections(keyring, ['openai'])

    state = creds.evaluate(_connection_spec(), connections)

    assert state['status'] == creds.AVAILABLE
    assert state['connections'] == []


async def test_a_team_the_caller_only_administers_is_not_counted():
    # credentials.list also returns the connections of a team the caller
    # administers without it being their home team; the ladder (own, home
    # team, workspace) never resolves their runs to it
    records = [_record('c1', 'Other team key', 'team', scopeId='team-administered')]
    keyring = _Keyring(records=records)
    connections = await creds.fetch_connections(keyring, ['openai'])

    assert creds.evaluate(_connection_spec(), connections)['status'] == creds.AVAILABLE


async def test_without_a_home_team_no_team_connection_is_counted():
    records = [_record('c1', 'Team key', 'team'), _record('c2', 'Org key', 'org')]
    keyring = _Keyring(records=records, context={'homeTeam': None})
    connections = await creds.fetch_connections(keyring, ['openai'])

    state = creds.evaluate(_connection_spec(), connections)

    assert state['status'] == creds.CONNECTED
    assert state['connections'] == [{'id': 'c2', 'name': 'Org key', 'level': 'org'}]


@pytest.mark.parametrize(
    'context',
    [
        RuntimeError('no session'),
        ['not', 'an', 'object'],
        {},  # an empty reply: says nothing about the home team
        {'homeTeam': {'id': 7}},  # an id that is not a string
        {'homeTeam': {'name': 'Home'}},  # no id at all
    ],
)
async def test_a_failed_context_read_is_unconfirmed_never_available(context):
    keyring = _Keyring(records=[_record('c1', 'Mine', 'user')], context=context)
    connections = await creds.fetch_connections(keyring, ['openai'])

    assert creds.evaluate(_connection_spec(), connections)['status'] == creds.UNCONFIRMED


async def test_a_failed_list_is_unconfirmed_never_available():
    keyring = _Keyring(records=RuntimeError('keyring down'))
    connections = await creds.fetch_connections(keyring, ['openai', 'qdrant'])

    for name in ('llm_openai', 'store_qdrant'):
        assert creds.evaluate(_connection_spec(name), connections)['status'] == creds.UNCONFIRMED, name


async def test_a_list_answer_that_is_not_a_list_is_unconfirmed_for_every_type():
    keyring = _Keyring(records={'credentials': []})
    connections = await creds.fetch_connections(keyring, ['openai', 'qdrant'])

    for name in ('llm_openai', 'store_qdrant'):
        assert creds.evaluate(_connection_spec(name), connections)['status'] == creds.UNCONFIRMED, name


@pytest.mark.parametrize(
    ('failure', 'reason'),
    [
        (RuntimeError('no rrext_credentials'), 'no rrext_credentials'),
        (None, 'answered NoneType, not a list'),
        ({'types': [{'type': 'openai', 'label': 'OpenAI'}]}, 'answered dict, not a list'),
    ],
)
async def test_a_failed_types_read_is_unconfirmed_and_lists_nothing(failure, reason, caplog):
    # None and a dict stand for answers that are not a list: they say nothing
    # about what is served, so they must not make every type unavailable here.
    # The logged reason shows each is refused as malformed, not read as a
    # server that serves nothing.
    keyring = _Keyring(types=failure, records=[_record('c1', 'Mine', 'user')])
    with caplog.at_level('WARNING', logger=creds.__name__):
        connections = await creds.fetch_connections(keyring, ['openai'])

    assert connections.served is None
    assert creds.evaluate(_connection_spec(), connections)['status'] == creds.UNCONFIRMED
    assert keyring.list_calls == 0
    assert reason in caplog.text


async def test_an_empty_types_answer_is_unconfirmed_not_unavailable_here():
    # The catalog came from the engine with connection nodes in it, so a
    # server serving no type at all contradicts it
    keyring = _Keyring(types=(), records=[_record('c1', 'Mine', 'user')])
    connections = await creds.fetch_connections(keyring, ['openai'])

    assert creds.evaluate(_connection_spec(), connections)['status'] == creds.UNCONFIRMED
    assert keyring.list_calls == 0


async def test_a_type_the_server_does_not_serve_is_unavailable_here():
    keyring = _Keyring(types=('qdrant',), records=[_record('c1', 'Mine', 'user')])
    connections = await creds.fetch_connections(keyring, ['openai', 'qdrant'])

    assert creds.evaluate(_connection_spec(), connections)['status'] == creds.UNAVAILABLE_HERE
    assert creds.evaluate(_connection_spec('store_qdrant'), connections)['status'] == creds.AVAILABLE


async def test_a_types_list_with_a_malformed_entry_is_unconfirmed_not_unavailable_here():
    # Not a complete answer, so it cannot say openai is unserved
    keyring = _Keyring(records=[_record('c1', 'Mine', 'user')])

    async def raw_types():
        return [{'type': 'qdrant', 'label': 'Qdrant'}, {}]

    keyring.credential_types = raw_types
    connections = await creds.fetch_connections(keyring, ['openai', 'qdrant'])

    assert creds.evaluate(_connection_spec(), connections)['status'] == creds.UNCONFIRMED
    assert keyring.list_calls == 0


@pytest.mark.parametrize(
    'malformed',
    [
        None,  # not an object
        {'id': 'c9', 'scope': 'user', 'status': 'active'},  # no type
        {'id': 'c9', 'type': 7, 'scope': 'user', 'status': 'active'},  # a type that is not a string
        {'type': 'openai', 'scope': 'user', 'status': 'active'},  # a row the call needs, with no id
    ],
)
async def test_a_malformed_list_row_is_unconfirmed_never_available(malformed):
    # Skipping the row could drop the caller's only connection and read "none"
    keyring = _Keyring(records=[_record('c1', 'Off', 'user', status='disabled'), malformed])
    connections = await creds.fetch_connections(keyring, ['openai'])

    assert creds.evaluate(_connection_spec(), connections)['status'] == creds.UNCONFIRMED


async def test_a_well_formed_row_of_another_type_is_skipped_without_its_id():
    # Only the rows the call needs must name an id; others are not read
    other = {'type': 'qdrant', 'scope': 'user', 'status': 'active'}
    keyring = _Keyring(records=[_record('c1', 'Mine', 'user'), other])
    connections = await creds.fetch_connections(keyring, ['openai'])

    assert creds.evaluate(_connection_spec(), connections)['status'] == creds.CONNECTED


class _Silent(_Keyring):
    """A seam client whose chosen read is accepted and never answered."""

    def __init__(self, silent, **kwargs):
        super().__init__(**kwargs)
        self.silent = silent

    async def _never(self):
        await asyncio.Event().wait()

    async def credential_types(self):
        return await (self._never() if self.silent == 'types' else super().credential_types())

    async def credential_list(self):
        return await (self._never() if self.silent == 'list' else super().credential_list())

    async def credential_context(self):
        return await (self._never() if self.silent == 'context' else super().credential_context())


@pytest.mark.parametrize('silent', ['types', 'list', 'context'])
async def test_a_read_the_engine_never_answers_times_out_unconfirmed(silent, monkeypatch):
    monkeypatch.setattr('ai.modules.mcp.credentials.DEFAULT_TIMEOUT_SECONDS', 0.05)
    keyring = _Silent(silent, records=[_record('c1', 'Mine', 'user')])
    connections = await asyncio.wait_for(creds.fetch_connections(keyring, ['openai']), timeout=5)

    assert creds.evaluate(_connection_spec(), connections)['status'] == creds.UNCONFIRMED


@pytest.mark.full
async def test_a_failed_list_read_leaves_no_context_read_running_past_its_deadline(monkeypatch):
    # gather does not cancel a sibling: the unanswered context read must still end at its own deadline
    monkeypatch.setattr('ai.modules.mcp.credentials.DEFAULT_TIMEOUT_SECONDS', 0.05)
    ended = asyncio.Event()

    class _ListFailsContextSilent(_Keyring):
        async def credential_list(self):
            raise RuntimeError('keyring down')

        async def credential_context(self):
            try:
                await asyncio.Event().wait()
            finally:
                ended.set()

    connections = await creds.fetch_connections(_ListFailsContextSilent(), ['openai'])

    assert creds.evaluate(_connection_spec(), connections)['status'] == creds.UNCONFIRMED
    await asyncio.wait_for(ended.wait(), timeout=2)


async def test_no_served_type_needed_reads_no_connections():
    keyring = _Keyring(types=('qdrant',))

    await creds.fetch_connections(keyring, ['openai'])

    assert (keyring.list_calls, keyring.context_calls) == (0, 0)


def test_connections_never_read_are_unconfirmed():
    assert creds.evaluate(_connection_spec())['status'] == creds.UNCONFIRMED


async def test_one_list_and_one_context_read_serve_every_type():
    qdrant = _record('c2', 'Vectors', 'org', type='qdrant')
    keyring = _Keyring(records=[_record('c1', 'Mine', 'user'), qdrant])

    connections = await creds.fetch_connections(keyring, ['openai', 'qdrant', 'openai'])

    assert (keyring.list_calls, keyring.context_calls) == (1, 1)
    assert connections.usable == {
        'openai': ({'id': 'c1', 'name': 'Mine', 'level': 'user'},),
        'qdrant': ({'id': 'c2', 'name': 'Vectors', 'level': 'org'},),
    }


async def test_a_connection_node_is_never_configured_and_never_has_a_wiring():
    keyring = _Keyring(records=[_record('c1', 'Mine', 'user')])
    connections = await creds.fetch_connections(keyring, ['openai'])
    spec = _connection_spec()

    described = creds.describe_state(spec, creds.evaluate(spec, connections))

    assert described['status'] == creds.CONNECTED
    assert 'wiring' not in described
    assert described['connection'] == 'openai'
    assert described['scopes'] == []
    # Even connected, the connection still has to be chosen for the node
    assert 'choose it for this node' in described['setup']['how']


async def test_the_setup_block_lists_connections_by_id_name_and_level_only():
    # The reply goes to a third-party model: no field value, origin, owner or
    # allowed scope of a connection may ride in it, and no secret ever
    records = [_record('c1', 'Mine', 'user'), _record('c2', 'Team key', 'team'), _record('c3', 'Org key', 'org')]
    keyring = _Keyring(records=records)
    connections = await creds.fetch_connections(keyring, ['openai'])
    spec = _connection_spec()

    described = creds.describe_state(spec, creds.evaluate(spec, connections))

    setup = described['setup']
    assert setup['connections'] == [
        {'id': 'c1', 'name': 'Mine', 'level': 'user'},
        {'id': 'c2', 'name': 'Team key', 'level': 'team'},
        {'id': 'c3', 'name': 'Org key', 'level': 'org'},
    ]
    assert 'Add a new OpenAI connection in RocketRide: Settings > Agent Connections' in setup['how']
    assert setup['label'] == 'OpenAI'
    reply = json.dumps(described)
    for sentinel in SECRET_SENTINELS:
        assert sentinel not in reply, sentinel
    assert 'value' not in setup
    assert all(set(row) == set(creds.CONNECTION_ROW_KEYS) for row in setup['connections'])


async def test_the_setup_block_of_a_scoped_node_says_what_the_connection_must_allow():
    keyring = _Keyring()
    connections = await creds.fetch_connections(keyring, ['qdrant'])
    spec = _connection_spec('store_qdrant')

    described = creds.describe_state(spec, creds.evaluate(spec, connections))

    assert described['status'] == creds.AVAILABLE
    assert described['scopes'] == [{'field': 'collection'}]
    assert 'must allow' in described['setup']['how']


async def test_an_unavailable_type_says_this_server_cannot_run_the_node():
    keyring = _Keyring(types=('qdrant',))
    connections = await creds.fetch_connections(keyring, ['openai'])
    spec = _connection_spec()

    setup = creds.describe_state(spec, creds.evaluate(spec, connections))['setup']

    assert 'does not serve OpenAI connections' in setup['how']
    assert setup['connections'] == []


async def test_an_unconfirmed_setup_block_says_the_read_failed():
    keyring = _Keyring(types=RuntimeError('down'))
    connections = await creds.fetch_connections(keyring, ['openai'])
    spec = _connection_spec()

    setup = creds.describe_state(spec, creds.evaluate(spec, connections))['setup']

    assert 'could not be read' in setup['note']


def test_connection_kinds_name_only_the_connection_nodes():
    catalog = creds.catalog_from_definitions({**DEFINITIONS, 'llm_openai': CONNECTION_DEFINITIONS['llm_openai']})

    assert sorted(catalog) == ['llm_openai', 'store_qdrant']
    assert creds.connection_kinds(catalog.values()) == ['openai']
    assert creds.connection_kinds([catalog['store_qdrant']]) == []


# ==== The catalog from the services list (summaries) =========================

#: The summaries the services list carries for DEFINITIONS' Qdrant and
#: CONNECTION_DEFINITIONS' OpenAI: no properties, the credentials block for a
#: connection node and the secret settings for a node with no block.
SUMMARIES = {
    'store_qdrant': {
        'title': 'Qdrant',
        'documentation': 'https://qdrant.tech/documentation/',
        'secrets': [{'path': 'apikey', 'title': 'API key', 'required': True}],
    },
    'llm_openai': {
        'title': 'OpenAI',
        'documentation': 'https://platform.openai.com/docs',
        'credentials': {'type': 'openai', 'label': 'OpenAI'},
    },
}


def test_a_summary_with_a_credentials_block_is_the_connection_node_its_definition_is():
    catalog = creds.catalog_from_summaries({'llm_openai': SUMMARIES['llm_openai']})

    assert catalog == {'llm_openai': _connection_spec()}


def test_a_summary_block_gives_its_type_label_and_scopes_as_the_definition_reading_does():
    block = {'type': 'postgres', 'label': 'PostgreSQL', 'scopes': ['write', {'field': 'database'}]}

    spec = creds.catalog_from_summaries({'db_postgres': {'title': 'PostgreSQL', 'credentials': block}})['db_postgres']

    assert (spec.connection, spec.connection_label, spec.scopes, spec.fields) == (
        'postgres',
        'PostgreSQL',
        ('write', {'field': 'database'}),
        (),
    )
    definition = {'title': 'PostgreSQL', 'credentials': block}
    assert spec == creds.catalog_from_definitions({'db_postgres': definition})['db_postgres']


def test_a_summary_with_secret_settings_is_the_set_on_the_node_entry_its_definition_is():
    spec = creds.catalog_from_summaries({'store_qdrant': SUMMARIES['store_qdrant']})['store_qdrant']

    assert spec == _spec()
    assert creds.evaluate(spec)['status'] == creds.SET_ON_NODE
    assert creds.setup_block(spec)['settings'] == [{'title': 'API key', 'path': 'apikey', 'required': True}]


def test_a_summary_secret_keeps_its_required_flag_and_falls_back_to_its_path_for_a_title():
    summary = {'title': 'Rows', 'secrets': [{'path': 'rows.token', 'title': '', 'required': False}]}

    spec = creds.catalog_from_summaries({'tool_rows': summary})['tool_rows']

    assert spec.fields == (creds.CredField(path='rows.token', title='rows.token', required=False),)


def test_a_summary_with_neither_credentials_nor_secrets_is_not_listed():
    catalog = creds.catalog_from_summaries(
        {'ocr': {'title': 'OCR'}, 'parse': {'title': 'Parse', 'secrets': []}, **SUMMARIES}
    )

    assert sorted(catalog) == ['llm_openai', 'store_qdrant']


def test_a_summary_with_a_block_ignores_its_secrets():
    summary = {**SUMMARIES['llm_openai'], 'secrets': [{'path': 'apikey', 'title': 'API key', 'required': True}]}

    spec = creds.catalog_from_summaries({'llm_openai': summary})['llm_openai']

    assert spec.connection == 'openai'
    assert spec.fields == ()


@pytest.mark.parametrize('services', [None, [], 'services'])
def test_a_services_map_that_is_not_an_object_lists_nothing(services):
    assert creds.catalog_from_summaries(services) == {}


def test_a_malformed_summary_is_skipped_and_the_rest_are_listed():
    catalog = creds.catalog_from_summaries({'bad': 'not a summary', 'none': None, 'listed': ['x'], **SUMMARIES})

    assert sorted(catalog) == ['llm_openai', 'store_qdrant']


def test_a_malformed_secret_entry_is_left_out_and_a_malformed_secrets_member_holds_none():
    entries = ['apikey', None, {'title': 'No path'}, {'path': ''}, {'path': 7}, {'path': 'token', 'title': 'Token'}]

    catalog = creds.catalog_from_summaries(
        {'tool_x': {'title': 'X', 'secrets': entries}, 'tool_y': {'title': 'Y', 'secrets': {'path': 'token'}}}
    )

    assert sorted(catalog) == ['tool_x']
    assert catalog['tool_x'].fields == (creds.CredField(path='token', title='Token', required=True),)
