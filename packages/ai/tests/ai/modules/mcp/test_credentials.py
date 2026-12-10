# Copyright 2026 Aparavi Software AG. MIT License.
import asyncio
import json

import pytest

from ai.modules.mcp import credentials as creds

# A service definition as `getServices` emits it: the credential is declared
# by the property itself, via "env".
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


def test_exact_match_is_configured_with_wiring():
    state = creds.evaluate(_spec(), ['ROCKETRIDE_QDRANT_URL', 'ROCKETRIDE_QDRANT_APIKEY'])
    assert state['status'] == 'configured'
    assert state['wiring'] == {
        'url': '${ROCKETRIDE_QDRANT_URL}',
        'apikey': '${ROCKETRIDE_QDRANT_APIKEY}',
    }
    assert state['missing'] == []


def test_partial_match_lists_missing_and_is_unconfirmed():
    state = creds.evaluate(_spec(), ['ROCKETRIDE_QDRANT_URL'])
    assert state['status'] == 'unconfirmed'
    assert state['missing'] == ['ROCKETRIDE_QDRANT_APIKEY']
    assert state['wiring'] is None


def test_token_candidate_makes_unconfirmed():
    state = creds.evaluate(_spec(), ['ROCKETRIDE_QDRANT_PROD_KEY', 'ROCKETRIDE_ANTHROPIC_KEY'])
    assert state['status'] == 'unconfirmed'
    assert state['candidates'] == ['ROCKETRIDE_QDRANT_PROD_KEY']


def test_no_candidates_is_available():
    state = creds.evaluate(_spec(), ['ROCKETRIDE_ANTHROPIC_KEY'])
    assert state['status'] == 'available'
    assert state['candidates'] == []


def test_candidate_match_requires_part_boundary():
    """GIT must match GITHUB_TOKEN/GIT_PAT (part starts with token) but never
    DIGITALOCEAN_TOKEN (DI**GIT**ALOCEAN is a mid-part substring) — a wrong
    candidate is worse than none, because it gets proposed as a binding.
    """
    definitions = {
        'tool_git': {
            'title': 'tool_git',
            'properties': [
                {'name': 'token', 'type': 'string', 'secret': True, 'env': 'ROCKETRIDE_GIT_TOKEN'},
            ],
        },
    }
    spec = creds.catalog_from_definitions(definitions)['tool_git']

    state = creds.evaluate(spec, ['GITHUB_TOKEN', 'GIT_PAT', 'DIGITALOCEAN_TOKEN'])
    assert state['status'] == 'unconfirmed'
    assert state['candidates'] == ['GITHUB_TOKEN', 'GIT_PAT']

    state = creds.evaluate(spec, ['DIGITALOCEAN_TOKEN'])
    assert state['status'] == 'available'
    assert state['candidates'] == []


def test_env_error_is_unconfirmed_never_available():
    state = creds.evaluate(_spec(), None)
    assert state['status'] == 'unconfirmed'
    assert state['env_error'] is True


def test_node_tokens_drop_generic_prefixes():
    assert creds.node_tokens('store_qdrant') == frozenset({'QDRANT'})
    assert creds.node_tokens('llm_anthropic') == frozenset({'ANTHROPIC'})
    assert 'FALKORDB' in creds.node_tokens('graph_falkordb')


async def test_fetch_env_keys_swallows_errors():
    class Boom:
        async def get_environment_keys(self):
            raise RuntimeError('scope denied')

    assert await creds.fetch_env_keys(Boom()) is None


def test_setup_block_names_variables_and_how():
    block = creds.setup_block(_spec())
    assert block['variables'] == ['ROCKETRIDE_QDRANT_URL', 'ROCKETRIDE_QDRANT_APIKEY']
    assert 'rocketride' in block['how'].lower()
    assert block['docs'] == 'https://qdrant.tech/documentation/'


def test_node_without_env_is_not_an_integration():
    """A node with no credential needs no setup, so it must not show up as an
    integration the caller has to configure.
    """
    catalog = creds.catalog_from_definitions(
        {'tool_chartjs': {'title': 'Chart.js', 'properties': [{'name': 'theme', 'type': 'string'}]}}
    )
    assert catalog == {}


def test_env_found_inside_enum_branch_group_and_array():
    """Credentials are collected wherever the author put them: an enum branch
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
                                    {'name': 'pat', 'path': 'cloud.pat', 'secret': True, 'env': 'ROCKETRIDE_THING_PAT'}
                                ],
                            },
                            'local': {'title': 'Local', 'properties': [{'name': 'endpoint'}]},
                        },
                    },
                    {
                        'name': 'advanced',
                        'properties': [{'name': 'seed', 'path': 'advanced.seed', 'env': 'ROCKETRIDE_THING_SEED'}],
                    },
                    {
                        'name': 'hosts',
                        'type': 'array',
                        'item': {'name': 'hostKey', 'secret': True, 'env': 'ROCKETRIDE_THING_HOST_KEY'},
                    },
                ],
            }
        }
    )
    fields = catalog['tool_thing'].fields
    # A nested leaf is reported at the `path` the schema stamps on it - that is
    # where the resolver reads the value - while a leaf without one (the array
    # item) falls back to its bare name.
    assert {f.path for f in fields} == {'cloud.pat', 'advanced.seed', 'hostKey'}
    assert {f.suggests for f in fields} == {
        'ROCKETRIDE_THING_PAT',
        'ROCKETRIDE_THING_SEED',
        'ROCKETRIDE_THING_HOST_KEY',
    }
    # `secret` decides kind; an env-carrying plain setting is not a secret.
    assert {f.path: f.kind for f in fields} == {'cloud.pat': 'secret', 'advanced.seed': 'text', 'hostKey': 'secret'}


# ==== Wiring shape ===========================================================


def _nested_spec():
    """A node whose only credential sits inside the `cloud` branch."""
    return creds.catalog_from_definitions(
        {
            'tool_thing': {
                'title': 'Thing',
                'properties': [
                    {
                        'name': 'authType',
                        'type': 'string',
                        'enum': {
                            'cloud': {
                                'properties': [
                                    {
                                        'name': 'apikey',
                                        'path': 'cloud.apikey',
                                        'secret': True,
                                        'env': 'ROCKETRIDE_THING_APIKEY',
                                    }
                                ],
                            },
                        },
                    }
                ],
            }
        }
    )['tool_thing']


def test_nest_wiring_materialises_the_path_as_a_tree():
    assert creds.nest_wiring({'cloud.apikey': '${A}', 'cloud.region': '${B}', 'url': '${C}'}) == {
        'cloud': {'apikey': '${A}', 'region': '${B}'},
        'url': '${C}',
    }


def test_nest_wiring_leaves_top_level_paths_alone():
    assert creds.nest_wiring({'url': '${A}', 'apikey': '${B}'}) == {'url': '${A}', 'apikey': '${B}'}


def test_nest_wiring_rejects_a_leaf_that_is_also_a_group():
    with pytest.raises(ValueError, match='cloud'):
        creds.nest_wiring({'cloud': '${A}', 'cloud.apikey': '${B}'})
    with pytest.raises(ValueError, match='cloud'):
        creds.nest_wiring({'cloud.apikey': '${B}', 'cloud': '${A}'})


def test_a_leaf_with_a_non_string_path_or_env_is_left_out_not_fatal():
    out = []
    creds._walk_properties(
        [
            {'name': 'ok', 'env': 'ROCKETRIDE_OK', 'path': 'ok'},
            {'name': 'bad_path', 'env': 'ROCKETRIDE_BAD', 'path': 7},
            {'name': 'bad_env', 'env': ['ROCKETRIDE_LIST'], 'path': 'bad_env'},
            {'name': 'group', 'properties': [{'name': 'inner', 'env': 'ROCKETRIDE_INNER', 'path': 'group.inner'}]},
        ],
        out,
    )
    assert [f.path for f in out] == ['ok', 'group.inner']


def test_a_credential_path_collision_degrades_that_node_instead_of_failing(caplog):
    # A group and its child both carrying env: the tree cannot hold both; the
    # node is reported unconfirmed, the listing survives
    spec = creds.Integration(
        name='odd_node',
        title='Odd',
        docs='',
        fields=(
            creds.CredField(path='cloud', title='Cloud', kind='text', required=True, suggests='ROCKETRIDE_ODD_CLOUD'),
            creds.CredField(
                path='cloud.apikey', title='Key', kind='secret', required=True, suggests='ROCKETRIDE_ODD_KEY'
            ),
        ),
    )
    state = creds.evaluate(spec, ['ROCKETRIDE_ODD_CLOUD', 'ROCKETRIDE_ODD_KEY'])
    assert state['status'] == 'unconfirmed'
    assert state['wiring'] is None
    assert state['candidates'] == [], 'candidates are variable names a caller may bind, never paths'
    assert 'credential paths collide' in state['definition_error']
    assert 'credential paths collide' in caplog.text
    shaped = creds.describe_state(spec, state)
    assert shaped['status'] == 'unconfirmed' and 'setup' in shaped
    assert shaped['definition_error'] == state['definition_error'], (
        'the caller must see the defect is in the definition'
    )


def test_configured_wiring_is_nested_where_the_resolver_reads():
    """A caller copying `wiring` into config.parameters must land the secret at
    its nested path: that is where the resolver looks for it, so a flat key is
    a setting the node never sees.
    """
    state = creds.evaluate(_nested_spec(), ['ROCKETRIDE_THING_APIKEY'])
    assert state['status'] == 'configured'
    assert state['wiring'] == {'cloud': {'apikey': '${ROCKETRIDE_THING_APIKEY}'}}


def test_resolver_refuses_a_flat_dotted_leaf_so_the_wiring_must_nest():
    """Pins WHY the wiring is nested: every reader addressed by path descends object
    by object, so a value written as one flat dotted key is never reached. The
    resolver refuses the flat form outright; nesting is the only shape.
    """
    from rocketlib.config import ConfigError, resolveConfig

    from tests.rocketlib.schemas import GOOGLE_WORKSPACE

    nested = resolveConfig(GOOGLE_WORKSPACE, {'service': {'adminEmail': 'a@b', 'serviceKey': 'k'}})
    assert nested.serviceKey == 'k'
    with pytest.raises(ConfigError, match='"service.serviceKey" must be written nested'):
        resolveConfig(GOOGLE_WORKSPACE, {'service': {'adminEmail': 'a@b'}, 'service.serviceKey': 'k'})


# ==== Array-row credentials ==================================================


@pytest.mark.parametrize(
    'required_setting', [{}, {'required': True}, {'required': False}], ids=['omitted', 'true', 'false']
)
@pytest.mark.parametrize('row_variable_present', [False, True], ids=['variable_absent', 'variable_present'])
def test_array_row_credential_is_described_but_never_required_or_wired(required_setting, row_variable_present):
    """A credential the node reads inside list rows (an array item's property) must not
    gate readiness, request setup, or produce a top-level binding the node would
    ignore; it stays described so its variable name is discoverable. The
    item's own `required` cannot override this, whatever it says.
    """
    definitions = {
        'tool_x': {
            'title': 'X',
            'properties': [
                {'name': 'token', 'title': 'Token', 'secret': True, 'env': 'ROCKETRIDE_X_TOKEN'},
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
                                'env': 'ROCKETRIDE_X_ROW_VALUE',
                                **required_setting,
                            }
                        ],
                    },
                },
            ],
        }
    }
    spec = creds.catalog_from_definitions(definitions)['tool_x']
    assert [f.auto_wire for f in spec.fields] == [True, False]
    assert [f.required for f in spec.fields] == [True, False]
    assert creds.setup_block(spec)['variables'] == ['ROCKETRIDE_X_TOKEN']
    assert creds.evaluate(spec, [])['missing'] == ['ROCKETRIDE_X_TOKEN']
    env_keys = ['ROCKETRIDE_X_TOKEN']
    if row_variable_present:
        env_keys.append('ROCKETRIDE_X_ROW_VALUE')
    state = creds.evaluate(spec, env_keys)
    assert state['status'] == 'configured'
    assert state['missing'] == []
    assert state['wiring'] == {'token': '${ROCKETRIDE_X_TOKEN}'}


# --- nodes that run on a keyring connection (Agent Connections) -------------

# Definitions as the engine resolves them: the `credentials` block is the type
# it names (label, fields, auth templates) with the node's scopes as authored.
# Neither node declares an `env` property: before R276 both dropped out.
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
    """A seam client answering credential_types / credential_list / credential_context from fixed data.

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

        state = creds.evaluate(_connection_spec(), None, connections)

        assert state['status'] == creds.CONNECTED, scope
        assert state['connections'] == [{'id': 'c1', 'name': 'Shared key', 'level': scope}]


async def test_no_usable_connection_is_available():
    # A disabled connection and one the proxy will not serve cannot run the node
    records = [_record('c1', 'Off', 'user', status='disabled'), _record('c2', 'Broken', 'org', problem='bad origin')]
    keyring = _Keyring(records=records)
    connections = await creds.fetch_connections(keyring, ['openai'])

    state = creds.evaluate(_connection_spec(), None, connections)

    assert state['status'] == creds.AVAILABLE
    assert state['connections'] == []


async def test_a_team_the_caller_only_administers_is_not_counted():
    # credentials.list also returns the connections of a team the caller
    # administers without it being their home team; the ladder (own, home
    # team, workspace) never resolves their runs to it
    records = [_record('c1', 'Other team key', 'team', scopeId='team-administered')]
    keyring = _Keyring(records=records)
    connections = await creds.fetch_connections(keyring, ['openai'])

    assert creds.evaluate(_connection_spec(), None, connections)['status'] == creds.AVAILABLE


async def test_without_a_home_team_no_team_connection_is_counted():
    records = [_record('c1', 'Team key', 'team'), _record('c2', 'Org key', 'org')]
    keyring = _Keyring(records=records, context={'homeTeam': None})
    connections = await creds.fetch_connections(keyring, ['openai'])

    state = creds.evaluate(_connection_spec(), None, connections)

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

    assert creds.evaluate(_connection_spec(), None, connections)['status'] == creds.UNCONFIRMED


async def test_a_failed_list_is_unconfirmed_never_available():
    keyring = _Keyring(records=RuntimeError('keyring down'))
    connections = await creds.fetch_connections(keyring, ['openai', 'qdrant'])

    for name in ('llm_openai', 'store_qdrant'):
        assert creds.evaluate(_connection_spec(name), None, connections)['status'] == creds.UNCONFIRMED, name


async def test_a_list_answer_that_is_not_a_list_is_unconfirmed_for_every_type():
    keyring = _Keyring(records={'credentials': []})
    connections = await creds.fetch_connections(keyring, ['openai', 'qdrant'])

    for name in ('llm_openai', 'store_qdrant'):
        assert creds.evaluate(_connection_spec(name), None, connections)['status'] == creds.UNCONFIRMED, name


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
    assert creds.evaluate(_connection_spec(), None, connections)['status'] == creds.UNCONFIRMED
    assert keyring.list_calls == 0
    assert reason in caplog.text


async def test_an_empty_types_answer_is_unconfirmed_not_unavailable_here():
    # The catalog came from the engine with connection nodes in it, so a
    # server serving no type at all contradicts it
    keyring = _Keyring(types=(), records=[_record('c1', 'Mine', 'user')])
    connections = await creds.fetch_connections(keyring, ['openai'])

    assert creds.evaluate(_connection_spec(), None, connections)['status'] == creds.UNCONFIRMED
    assert keyring.list_calls == 0


async def test_a_type_the_server_does_not_serve_is_unavailable_here():
    keyring = _Keyring(types=('qdrant',), records=[_record('c1', 'Mine', 'user')])
    connections = await creds.fetch_connections(keyring, ['openai', 'qdrant'])

    assert creds.evaluate(_connection_spec(), None, connections)['status'] == creds.UNAVAILABLE_HERE
    assert creds.evaluate(_connection_spec('store_qdrant'), None, connections)['status'] == creds.AVAILABLE


async def test_a_types_list_with_a_malformed_entry_is_unconfirmed_not_unavailable_here():
    # Not a complete answer, so it cannot say openai is unserved
    keyring = _Keyring(records=[_record('c1', 'Mine', 'user')])

    async def raw_types():
        return [{'type': 'qdrant', 'label': 'Qdrant'}, {}]

    keyring.credential_types = raw_types
    connections = await creds.fetch_connections(keyring, ['openai', 'qdrant'])

    assert creds.evaluate(_connection_spec(), None, connections)['status'] == creds.UNCONFIRMED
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

    assert creds.evaluate(_connection_spec(), None, connections)['status'] == creds.UNCONFIRMED


async def test_a_well_formed_row_of_another_type_is_skipped_without_its_id():
    # Only the rows the call needs must name an id; others are not read
    other = {'type': 'qdrant', 'scope': 'user', 'status': 'active'}
    keyring = _Keyring(records=[_record('c1', 'Mine', 'user'), other])
    connections = await creds.fetch_connections(keyring, ['openai'])

    assert creds.evaluate(_connection_spec(), None, connections)['status'] == creds.CONNECTED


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
    monkeypatch.setattr('ai.modules.mcp.tools._common.DEFAULT_TIMEOUT_SECONDS', 0.05)
    keyring = _Silent(silent, records=[_record('c1', 'Mine', 'user')])
    connections = await asyncio.wait_for(creds.fetch_connections(keyring, ['openai']), timeout=5)

    assert creds.evaluate(_connection_spec(), None, connections)['status'] == creds.UNCONFIRMED


async def test_a_failed_list_read_leaves_no_context_read_running_past_its_deadline(monkeypatch):
    # gather does not cancel a sibling: the unanswered context read must still end at its own deadline
    monkeypatch.setattr('ai.modules.mcp.tools._common.DEFAULT_TIMEOUT_SECONDS', 0.05)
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

    assert creds.evaluate(_connection_spec(), None, connections)['status'] == creds.UNCONFIRMED
    await asyncio.wait_for(ended.wait(), timeout=2)


async def test_no_served_type_needed_reads_no_connections():
    keyring = _Keyring(types=('qdrant',))

    await creds.fetch_connections(keyring, ['openai'])

    assert (keyring.list_calls, keyring.context_calls) == (0, 0)


def test_connections_never_read_are_unconfirmed():
    assert creds.evaluate(_connection_spec(), ['ROCKETRIDE_OPENAI_KEY'])['status'] == creds.UNCONFIRMED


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

    described = creds.describe_state(spec, creds.evaluate(spec, None, connections))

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

    described = creds.describe_state(spec, creds.evaluate(spec, None, connections))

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

    described = creds.describe_state(spec, creds.evaluate(spec, None, connections))

    assert described['status'] == creds.AVAILABLE
    assert described['scopes'] == [{'field': 'collection'}]
    assert 'must allow' in described['setup']['how']


async def test_an_unavailable_type_says_this_server_cannot_run_the_node():
    keyring = _Keyring(types=('qdrant',))
    connections = await creds.fetch_connections(keyring, ['openai'])
    spec = _connection_spec()

    setup = creds.describe_state(spec, creds.evaluate(spec, None, connections))['setup']

    assert 'does not serve OpenAI connections' in setup['how']
    assert setup['connections'] == []


async def test_an_unconfirmed_setup_block_says_the_read_failed():
    keyring = _Keyring(types=RuntimeError('down'))
    connections = await creds.fetch_connections(keyring, ['openai'])
    spec = _connection_spec()

    setup = creds.describe_state(spec, creds.evaluate(spec, None, connections))['setup']

    assert 'could not be read' in setup['note']


def test_needs_env_keys_and_connection_kinds_split_the_catalog():
    catalog = creds.catalog_from_definitions({**DEFINITIONS, 'llm_openai': CONNECTION_DEFINITIONS['llm_openai']})

    assert creds.needs_env_keys(catalog.values()) is True
    assert creds.needs_env_keys([catalog['llm_openai']]) is False
    assert creds.connection_kinds(catalog.values()) == ['openai']
