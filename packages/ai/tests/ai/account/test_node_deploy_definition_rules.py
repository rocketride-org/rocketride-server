# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The node upload refuses a definition the server would refuse at every validate and start.

An uploaded node has no build and runs no node test, so the upload is the one
place its definition is checked: the credentials block's loader rules, the
form a credential type has on the platform's nodes, and the field rules
(``pattern``, ``reserved``) that would otherwise check nothing.
"""

import json
from types import SimpleNamespace

import pytest

from ai.account import account, node_deploy
from ai.account.audience import user_audience
from ai.credentials import credential_types as credential_types_module
from ai.credentials.credential_types import CredentialTypes, forget_credential_types
from ai.modules.task import node_store
from tests.ai.account.test_node_deploy import _add, _conn, _package, _versions
from tests.ai.account import test_node_deploy

# The account's real deployments backend and file store over a temp folder, as the upload tests use
rail = test_node_deploy.rail
pytestmark = pytest.mark.usefixtures('rail')

KEY = {'base': 'llm.cloud.apikey', 'title': 'API key', 'description': 'The key.', 'required': True}
AUTH = {'type': 'string', 'title': 'Auth', 'enum': [['connection', 'C'], ['none', 'N']], 'default': 'none'}

#: A credential type only the rail's platform nodes declare: the server's engine has no node of it
SHARED_FORM = {'type': 'qa_shared', 'label': 'QA shared', 'description': 'A shared form.'}


def _platform_declaration(**form):
    """The declaration a platform node of the shared type has on its rail row (``node_summary.declaration_of``)."""
    return {
        'protocol': 'rocketride.qa_platform://',
        'title': 'QA platform',
        'properties': [],
        'propertyDefinitions': {'qa_platform.apikey': KEY},
        'credentials': {**SHARED_FORM, 'properties': ['qa_platform.apikey'], **form},
    }


def _freeze_read_clock(monkeypatch):
    """
    The node store's clock for the bound between two reads of the rail (``UNKNOWN_TYPE_READ_SECONDS``) stands still,
    so every read after the first falls within it however long the test takes (the event loop keeps its own clock).
    """
    monkeypatch.setattr(node_store, 'time', SimpleNamespace(monotonic=lambda: 1000.0))


@pytest.fixture
def served(monkeypatch):
    """The platform's declarations as the node store last read them: one node of the shared type."""
    declarations = [_platform_declaration()]
    monkeypatch.setattr(node_store, 'declarations', lambda: (True, declarations))
    # The server's types are built from the declarations once and kept: built again from these, and dropped after
    forget_credential_types()
    yield declarations
    forget_credential_types()


def _with_credentials(credentials, definitions=None, properties=None):
    """A package whose definition has a credentials block over the field echo.apikey and a root setting echo.auth."""
    return _package(
        services={
            'title': 'Echo',
            'propertyDefinitions': {'echo.apikey': KEY, 'echo.auth': AUTH, **(definitions or {})},
            'properties': properties if properties is not None else ['echo.auth'],
            'credentials': credentials,
        }
    )


def _form(**changes):
    return {**SHARED_FORM, 'properties': ['echo.apikey'], **changes}


async def _refused(data, match):
    with pytest.raises(node_deploy.NodePackageInvalid, match=match):
        await _add(_conn(), data)
    assert await _versions() == []


async def _stored(data):
    await _add(_conn(), data)
    assert [entry['version'] for entry in await _versions()] == [1]


# =============================================================================
# THE CREDENTIALS BLOCK'S LOADER RULES
# =============================================================================


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'credentials, definitions, refusal',
    [
        (_form(when={'nosuchkey': ['connection']}), {}, '"credentials.when" names "nosuchkey", which is no setting'),
        (_form(when={'auth': ['bogus']}), {}, '"credentials.when" gives "auth" \'bogus\', which is not one of'),
        (
            _form(when={'auth': ['connection']}),
            {'echo.auth': {**AUTH, 'param': True}},
            '"credentials.when" names "auth", which is a parameter',
        ),
        (_form(scopes=[{'field': 'nosuchkey'}]), {}, 'a scope names "nosuchkey", which is no setting of the node'),
    ],
    ids=['when-names-no-setting', 'when-value-not-in-enum', 'when-names-a-parameter', 'scope-names-no-setting'],
)
async def test_a_credentials_block_every_validate_would_refuse_is_refused_at_upload(
    served, credentials, definitions, refusal
):
    await _refused(
        _with_credentials(credentials, definitions),
        f'The services.json of acme.echo declares its credential wrongly: {refusal}',
    )


@pytest.mark.asyncio
async def test_a_credentials_block_that_keeps_the_rules_is_stored(served):
    await _stored(_with_credentials(_form(when={'auth': ['connection']})))


# =============================================================================
# A CREDENTIAL TYPE ONLY THE NODE ITSELF DECLARES
# =============================================================================

OWN_TYPE = _form(type='qa_acme_own', label='Own')
NEW_TYPE_HINT = node_deploy.NEW_TYPE_HINT


@pytest.fixture
def platform(monkeypatch):
    """Set where the upload is made: on the platform's org or another, with or without a review step."""
    moved = []

    async def public_binding_changed(org_id):
        moved.append(org_id)

    monkeypatch.setattr(node_store, 'public_binding_changed', public_binding_changed)

    def on(platform_org, review_ladder):
        monkeypatch.setattr(account, 'platform_org_id', lambda: 'org-1' if platform_org else 'org-platform')
        monkeypatch.setattr(account, 'review_ladder', review_ladder)
        return moved

    return on


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'deploy_to, platform_org, review_ladder',
    [
        ('@me', True, False),
        ('@research', True, False),
        ('@org', True, False),
        ('@public', False, False),
        ('@public', False, True),
    ],
    ids=['me', 'team', 'org', 'public-other-org', 'public-other-org-reviewed'],
)
async def test_a_credential_type_only_the_node_itself_declares_is_refused_where_the_upload_points_another_audience(
    served, platform, deploy_to, platform_org, review_ladder
):
    """Validate, start and the connections API serve the types the platform's public nodes declare, for every caller."""
    moved = platform(platform_org, review_ladder)
    with pytest.raises(node_deploy.NodePackageInvalid) as refused:
        await _add(_conn(), _with_credentials(OWN_TYPE), deployTo=deploy_to)
    assert "'qa_acme_own', which is no credential type the server knows" in str(refused.value)
    assert NEW_TYPE_HINT in str(refused.value)
    assert await _versions() == []
    assert moved == []


@pytest.mark.asyncio
async def test_a_credential_type_published_to_public_on_the_platforms_org_in_the_same_upload_is_stored(
    served, platform
):
    """Its public binding reads the declarations again, so validate then knows the type."""
    moved = platform(True, False)
    body = (await _add(_conn(), _with_credentials(OWN_TYPE), deployTo='@public'))['body']
    assert [(entry['version'], entry['state']) for entry in await _versions()] == [(1, 'ready')]
    assert body['deployment']
    assert moved == ['org-1']


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'credentials, definitions, difference',
    [
        (_form(label='Not QA shared'), {}, 'its label differs'),
        (_form(properties=['echo.apikey', 'echo.org']), {'echo.org': {**KEY, 'title': 'Org'}}, 'the field "org"'),
    ],
    ids=['another-label', 'an-extra-field'],
)
async def test_a_public_upload_on_the_platforms_org_is_still_held_to_the_platforms_form_of_its_type(
    served, platform, credentials, definitions, difference
):
    """Only the node's own public form gives way to a version published there: another node's form still binds it."""
    moved = platform(True, False)
    with pytest.raises(
        node_deploy.NodePackageInvalid,
        match=f'The engine refuses the credential form of acme.echo: .*declared one way.*{difference}',
    ):
        await _add(_conn(), _with_credentials(credentials, definitions), deployTo='@public')
    assert await _versions() == []
    assert moved == []


@pytest.mark.asyncio
async def test_a_type_the_rail_holds_since_the_servers_last_read_is_no_new_type(stale, platform):
    """The table is read again first, as a validate reads it: a platform node's form, declared again, goes to @me."""
    platform(True, False)
    await _add(_conn(), _with_credentials(_form()), deployTo='@me')
    assert [entry['version'] for entry in await _versions()] == [1]
    assert stale == [1]


@pytest.fixture
def platform_rail(monkeypatch):
    """
    The upload on the platform's org of a server with no review step, the node store reading the declarations
    from the rail's own rows (no stand-in): it has read them once, and found none.
    """
    monkeypatch.setattr(account, 'platform_org_id', lambda: 'org-1')
    monkeypatch.setattr(account, 'review_ladder', False)
    for name, value in (
        ('_declarations', []),
        ('_declarations_unreadable', False),
        ('_refreshes_begun', 0),
        ('_refresh_kept', 0),
        ('_unknown_type_read', None),
        ('_unknown_type_read_at', None),
    ):
        monkeypatch.setattr(node_store, name, value)
    _freeze_read_clock(monkeypatch)
    forget_credential_types()
    yield
    forget_credential_types()


ACTOR = {'userId': 'u1', 'displayName': 'u1'}


def _served_types():
    from ai.credentials.credential_types import credential_types

    return {kind.name for kind in credential_types()}


def _pointer(conn):
    """The pipe door (deploy, enable) on the same session as ``conn``."""
    from ai.modules.task.commands.cmd_pipe import DeployPipeCommands

    pointer = DeployPipeCommands.__new__(DeployPipeCommands)
    pointer.__dict__.update(conn.__dict__)
    return pointer


async def _point(conn, team, version, project='acme.echo'):
    return await _pointer(conn)._deploy_deploy({}, {'projectId': project, 'version': version, 'teamId': team})


@pytest.mark.asyncio
async def test_a_new_type_uploaded_with_no_target_comes_in_when_public_is_pointed_at_it(platform_rail):
    """Upload first and publish later, as on develop: the type is refused only where no public version serves it."""
    conn = _conn()
    await _add(conn, _with_credentials(OWN_TYPE))
    assert [entry['version'] for entry in await _versions()] == [1]
    assert 'qa_acme_own' not in _served_types()

    with pytest.raises(node_deploy.NodePackageInvalid) as refused:
        await _point(conn, '@me', 1)
    assert "'qa_acme_own', which is no credential type the server knows" in str(refused.value)
    assert NEW_TYPE_HINT in str(refused.value)
    assert await account.deployments_get('org-1', user_audience('u1'), 'acme.echo') is None

    await _point(conn, '@public', 1)
    assert 'qa_acme_own' in _served_types()
    await _point(conn, '@me', 1)


@pytest.mark.asyncio
async def test_public_on_another_org_brings_in_no_new_type(served, platform):
    """
    Validate reads the types of the platform org's public nodes only (``refresh_declarations``): another org's
    ``@public`` would store a binding whose node every validate refuses.
    """
    moved = platform(False, False)
    conn = _conn()
    await _add(conn, _with_credentials(OWN_TYPE))
    assert [entry['version'] for entry in await _versions()] == [1]

    with pytest.raises(node_deploy.NodePackageInvalid) as refused:
        await _point(conn, '@public', 1)
    assert "'qa_acme_own', which is no credential type the server knows" in str(refused.value)
    assert await account.deployments_get('org-1', '@public', 'acme.echo') is None
    assert moved == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'binding',
    [None, 'enabled', 'errored', 'removed', 'disabled'],
    ids=['missing', 'enabled-on-another-version', 'errored', 'removed', 'disabled'],
)
async def test_a_new_type_comes_in_public_where_the_publish_serves_it_and_a_disabled_one_on_enable(
    platform_rail, binding
):
    """
    A publish moves the ``@public`` binding and enables it, except one its owner disabled: only enable lifts that,
    and the type comes in then.
    """
    conn = _conn()
    await _add(conn, _package(), **({'deployTo': '@public'} if binding else {}))
    if binding not in (None, 'enabled'):
        await account.deployments_set_state('org-1', '@public', 'acme.echo', binding, ACTOR)

    await _add(conn, _with_credentials(OWN_TYPE), deployTo='@public')
    assert [entry['version'] for entry in await _versions()] == [2, 1]
    binding_now = await account.deployments_get('org-1', '@public', 'acme.echo')
    if binding != 'disabled':
        assert binding_now['state'] == 'enabled'
        assert 'qa_acme_own' in _served_types()
        return
    assert (binding_now['state'], binding_now['version']) == ('disabled', 2)
    assert 'qa_acme_own' not in _served_types()
    await _pointer(conn)._deploy_enable({}, {'projectId': 'acme.echo', 'teamId': '@public'})
    assert 'qa_acme_own' in _served_types()


def _other_node(credentials, definitions):
    """Another developer node, acme.other, with a credentials block over its own fields."""
    return _package(
        module='acme__other',
        services={'title': 'Other', 'propertyDefinitions': definitions, 'properties': [], 'credentials': credentials},
    )


ROLL_TYPE = {'type': 'qa_roll', 'label': 'Roll', 'description': 'A form that moved.'}


@pytest.mark.asyncio
async def test_a_public_rollback_to_a_form_another_public_node_no_longer_shares_is_refused(platform_rail):
    """
    v1 has field token, v2 field apikey is on ``@public``, and another public node of the type has apikey too:
    pointing ``@public`` back at v1 would serve two forms of one type.
    """
    conn = _conn()
    token = {**KEY, 'title': 'Token'}
    await _add(
        conn, _with_credentials({**ROLL_TYPE, 'properties': ['echo.token']}, {'echo.token': token}), deployTo='@public'
    )
    await _add(conn, _with_credentials({**ROLL_TYPE, 'properties': ['echo.apikey']}), deployTo='@public')
    await _add(
        conn, _other_node({**ROLL_TYPE, 'properties': ['other.apikey']}, {'other.apikey': KEY}), deployTo='@public'
    )

    with pytest.raises(
        node_deploy.NodePackageInvalid,
        match='The engine refuses the credential form of acme.echo v1: .*declared one way',
    ):
        await _point(conn, '@public', 1)
    assert (await account.deployments_get('org-1', '@public', 'acme.echo'))['version'] == 2
    await _point(conn, '@public', 2)


@pytest.mark.asyncio
async def test_enabling_a_disabled_public_version_whose_form_another_public_node_does_not_share_is_refused(
    platform_rail,
):
    """
    ``@public`` is bound to v1 (field token) but disabled, so it serves nothing, and another public node of the type
    has field apikey: enabling it would serve two forms of one type.
    """
    conn = _conn()
    token = {**KEY, 'title': 'Token'}
    await _add(
        conn, _with_credentials({**ROLL_TYPE, 'properties': ['echo.token']}, {'echo.token': token}), deployTo='@public'
    )
    await _pointer(conn)._deploy_disable({}, {'projectId': 'acme.echo', 'teamId': '@public'})
    await _add(
        conn, _other_node({**ROLL_TYPE, 'properties': ['other.apikey']}, {'other.apikey': KEY}), deployTo='@public'
    )

    with pytest.raises(
        node_deploy.NodePackageInvalid,
        match='The engine refuses the credential form of acme.echo v1: .*declared one way',
    ):
        await _pointer(conn)._deploy_enable({}, {'projectId': 'acme.echo', 'teamId': '@public'})
    binding = await account.deployments_get('org-1', '@public', 'acme.echo')
    assert (binding['state'], binding['version']) == ('disabled', 1)


@pytest.mark.asyncio
async def test_another_audience_is_pointed_only_at_the_form_the_nodes_public_version_serves(platform_rail):
    """Validate reads the type from the node's public version: a version of another form serves no other audience."""
    conn = _conn()
    await _add(conn, _with_credentials(OWN_TYPE), deployTo='@public')
    await _add(conn, _with_credentials({**OWN_TYPE, 'label': 'Other label'}))

    with pytest.raises(
        node_deploy.NodePackageInvalid,
        match='acme.echo v2: .*declared one way.*acme.echo.public is its version on `@public`',
    ):
        await _point(conn, '@me', 2)
    await _point(conn, '@me', 1)


@pytest.mark.asyncio
async def test_a_type_that_comes_in_public_still_keeps_the_loader_rules(served, platform):
    platform(True, False)
    with pytest.raises(
        node_deploy.NodePackageInvalid, match='"credentials.when" names "nosuchkey", which is no setting'
    ):
        await _add(_conn(), _with_credentials({**OWN_TYPE, 'when': {'nosuchkey': ['connection']}}), deployTo='@public')
    assert await _versions() == []


@pytest.mark.asyncio
async def test_the_hint_is_given_for_a_new_type_only(served, platform, monkeypatch):
    """Not for a served type's other refusals, nor for a type the engine left out of the table for a reason."""
    platform(True, False)
    with pytest.raises(node_deploy.NodePackageInvalid) as refused:
        await _add(_conn(), _with_credentials(_form(when={'nosuchkey': ['connection']})), deployTo='@me')
    assert NEW_TYPE_HINT not in str(refused.value)

    left_out = CredentialTypes(refused={'qa_acme_own': 'declared one way in a and another in b'})
    monkeypatch.setattr(credential_types_module, 'credential_types', lambda: left_out)
    with pytest.raises(node_deploy.NodePackageInvalid) as refused:
        await _add(_conn(), _with_credentials(OWN_TYPE), deployTo='@me')
    assert "'qa_acme_own', which is no credential type the server" in str(refused.value)
    assert NEW_TYPE_HINT not in str(refused.value)


@pytest.mark.asyncio
async def test_a_form_is_refused_while_the_servers_credential_types_could_not_be_read(monkeypatch):
    monkeypatch.setattr(node_store, 'declarations', lambda: (False, []))

    await _refused(_with_credentials(_form()), r"cannot be checked: the server's node credential types are not known")


@pytest.mark.asyncio
async def test_a_node_with_no_credentials_block_needs_no_credential_types(monkeypatch):
    monkeypatch.setattr(node_store, 'declarations', lambda: (False, []))

    await _stored(_package())


@pytest.fixture
def stale(monkeypatch):
    """
    The server read the platform's declarations before a platform node of the shared type was written (a seed,
    another server): the rail holds it, and a read of it finds it. Yields how many reads were made.
    """
    reads = []

    async def refresh():
        reads.append(1)
        node_store._declarations = [_platform_declaration()]
        forget_credential_types()

    monkeypatch.setattr(node_store, '_declarations', [])
    monkeypatch.setattr(node_store, '_unknown_type_read', None)
    monkeypatch.setattr(node_store, '_unknown_type_read_at', None)
    monkeypatch.setattr(node_store, 'refresh_declarations', refresh)
    forget_credential_types()
    yield reads
    forget_credential_types()


@pytest.mark.asyncio
async def test_a_form_is_compared_with_the_platforms_form_the_rail_holds_since_the_servers_last_read(stale):
    await _refused(
        _with_credentials(_form(label='Not QA shared')),
        'The engine refuses the credential form of acme.echo: .*declared one way.*its label differs',
    )
    assert stale == [1]


@pytest.mark.asyncio
async def test_the_rail_is_read_again_only_for_a_type_the_server_does_not_hold(stale):
    """A node with no credentials block, or one whose type the server holds, asks for no read."""
    await _stored(_package())
    node_store._declarations = [_platform_declaration()]
    forget_credential_types()
    await _add(_conn(), _with_credentials(_form()))

    assert stale == []


@pytest.fixture
def rail_reads(monkeypatch):
    """
    The node store's own reads of the platform's public rows, from a store that has read none: each read takes the
    next answer, a list of declarations or an exception (the rail could not be read). Yields the answers left.
    """
    answers = []

    async def publish_list(org_id, kind, audiences):
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return [
            {
                'projectId': provider_of(one),
                'orgId': 'platform',
                'state': 'enabled',
                'artifactState': 'ready',
                'node': {'declaration': one},
            }
            for one in answer
        ]

    from ai.common.node_summary import provider_of

    monkeypatch.setattr(node_store.account, 'publish_list', publish_list)
    _freeze_read_clock(monkeypatch)
    monkeypatch.setattr(node_store.account, 'platform_org_id', lambda: 'platform')
    for name, value in (
        ('_declarations', None),
        ('_declarations_unreadable', False),
        ('_refreshes_begun', 0),
        ('_refresh_kept', 0),
        ('_unknown_type_read', None),
        ('_unknown_type_read_at', None),
    ):
        monkeypatch.setattr(node_store, name, value)
    forget_credential_types()
    yield answers
    forget_credential_types()


@pytest.mark.asyncio
async def test_a_form_is_not_compared_with_declarations_a_failed_read_left_behind(rail_reads):
    """A read succeeded, then the rail could not be read: the form is refused until the rail answers again."""
    rail_reads.extend([[], OSError('rail down'), OSError('rail down'), OSError('rail down')])
    await node_store.refresh_declarations()
    await node_store.refresh_declarations()
    assert node_store.declarations() == (True, []) and node_store.unavailable()

    for credentials in (_form(label='Not QA shared'), _form()):
        await _refused(
            _with_credentials(credentials),
            r"The credential form of acme.echo cannot be checked: the server's node credential types are not known "
            r'\(NODE_REGISTRY_UNAVAILABLE: .*\); upload it again later',
        )


@pytest.mark.asyncio
async def test_a_form_is_checked_again_once_the_rail_answers_after_a_failed_read(rail_reads):
    """The upload reads the rail itself after a failed read: a good form is stored and a differing one refused."""
    rail_reads.extend([[_platform_declaration()], OSError('rail down'), [_platform_declaration()]])
    await node_store.refresh_declarations()
    await node_store.refresh_declarations()
    assert node_store.unavailable()

    await _stored(_with_credentials(_form()))
    assert node_store.unavailable() is None and rail_reads == []
    # The differing form reads the rail once more (a form that differs from the one held), and is still refused
    rail_reads.append([_platform_declaration()])
    with pytest.raises(node_deploy.NodePackageInvalid, match='declared one way.*its label differs'):
        await _add(_conn(), _with_credentials(_form(label='Not QA shared')))
    assert rail_reads == []


@pytest.mark.asyncio
async def test_a_form_that_differs_from_the_held_one_is_compared_again_after_one_read(rail_reads):
    """Another server changed the platform's form of the type since this one read it: the upload reads it again."""
    rail_reads.extend([[_platform_declaration(label='Old')], [_platform_declaration(label='New')]])
    await node_store.refresh_declarations()

    await _stored(_with_credentials(_form(label='New')))
    assert rail_reads == []


@pytest.mark.asyncio
async def test_a_form_that_differs_reads_the_rail_at_most_once_in_the_shared_interval(rail_reads):
    """A differing form is refused after one read; another right after it reads nothing (UNKNOWN_TYPE_READ_SECONDS)."""
    rail_reads.extend([[_platform_declaration()], [_platform_declaration()]])
    await node_store.refresh_declarations()

    for _ in range(2):
        await _refused(
            _with_credentials(_form(label='Not QA shared')),
            'The engine refuses the credential form of acme.echo: .*declared one way.*its label differs',
        )
    assert rail_reads == [] and node_store.unavailable() is None


@pytest.mark.asyncio
async def test_a_form_that_matches_the_held_one_reads_nothing(rail_reads):
    rail_reads.extend([[_platform_declaration()]])
    await node_store.refresh_declarations()

    await _stored(_with_credentials(_form()))
    assert node_store.unavailable() is None


@pytest.mark.asyncio
async def test_a_new_type_does_not_come_in_public_while_the_rail_cannot_be_read(rail_reads, platform):
    """Its form could not be compared with a platform node of the type written since the last read."""
    rail_reads.extend([[], OSError('rail down'), OSError('rail down')])
    await node_store.refresh_declarations()
    await node_store.refresh_declarations()
    moved = platform(True, False)

    with pytest.raises(node_deploy.NodePackageInvalid, match='cannot be checked: .*; upload it again later'):
        await _add(_conn(), _with_credentials(OWN_TYPE), deployTo='@public')
    assert await _versions() == []
    assert moved == [] and rail_reads == []


@pytest.mark.asyncio
async def test_a_failed_read_holds_back_no_node_that_declares_no_form(rail_reads):
    rail_reads.extend([[], OSError('rail down')])
    await node_store.refresh_declarations()
    await node_store.refresh_declarations()

    await _stored(_package())
    assert node_store.unavailable() and rail_reads == []


# =============================================================================
# THE FORM OF A SHARED TYPE
# =============================================================================


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'credentials, definitions, difference',
    [
        (_form(properties=['echo.key']), {'echo.key': KEY}, 'the field "key" is only in acme.echo'),
        (_form(properties=['echo.apikey', 'echo.org']), {'echo.org': {**KEY, 'title': 'Org'}}, 'the field "org"'),
        (_form(properties=['echo.org', 'echo.apikey']), {'echo.org': {**KEY, 'title': 'Org'}}, 'the field "org"'),
        (_form(label='Not QA shared'), {}, 'its label differs'),
    ],
    ids=['another-field', 'an-extra-field', 'an-extra-field-first', 'another-label'],
)
async def test_a_form_that_differs_from_the_platforms_form_of_its_type_is_refused(
    served, credentials, definitions, difference
):
    await _refused(
        _with_credentials(credentials, definitions),
        f'The engine refuses the credential form of acme.echo: .*declared one way.*{difference}',
    )


@pytest.mark.asyncio
async def test_the_platforms_form_of_a_shared_type_is_stored(served):
    await _stored(_with_credentials(_form()))


@pytest.mark.asyncio
async def test_the_same_fields_in_another_order_are_refused(monkeypatch):
    two = _platform_declaration(properties=['qa_platform.apikey', 'qa_platform.org'])
    two['propertyDefinitions']['qa_platform.org'] = {**KEY, 'title': 'Org'}
    monkeypatch.setattr(node_store, 'declarations', lambda: (True, [two]))

    await _refused(
        _with_credentials(_form(properties=['echo.org', 'echo.apikey']), {'echo.org': {**KEY, 'title': 'Org'}}),
        'The engine refuses the credential form of acme.echo: .*declared one way',
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'deploy_to, label, stored',
    [
        (None, 'Own', True),
        ('@me', 'Own', True),
        (None, 'Other label', True),
        ('@me', 'Other label', False),
        ('@org', 'Other label', False),
        ('@public', 'Other label', True),
    ],
    ids=['same-form', 'same-form-me', 'other-form', 'other-form-me', 'other-form-org', 'other-form-public'],
)
async def test_a_new_version_replaces_its_own_public_form_only_when_published_where_that_one_is_read(
    monkeypatch, platform, deploy_to, label, stored
):
    """
    Validate reads the type from the node's public version: anywhere else a new form would not be the one read. With
    no target the version is stored, and is checked when an audience is pointed at it.
    """
    own = {**_platform_declaration(), 'protocol': 'acme.echo://'}
    own['credentials'] = {**OWN_TYPE, 'properties': ['qa_platform.apikey']}
    monkeypatch.setattr(node_store, 'declarations', lambda: (True, [own]))
    forget_credential_types()
    platform(True, False)
    arguments = {'deployTo': deploy_to} if deploy_to else {}
    data = _with_credentials({**OWN_TYPE, 'label': label})
    if stored:
        await _add(_conn(), data, **arguments)
        assert [entry['version'] for entry in await _versions()] == [1]
    else:
        with pytest.raises(
            node_deploy.NodePackageInvalid,
            match='refuses the credential form of acme.echo: .*declared one way.*acme.echo.public is its version on `@public`',
        ):
            await _add(_conn(), data, **arguments)
        assert await _versions() == []
    forget_credential_types()


# =============================================================================
# FIELD RULES THAT WOULD CHECK NOTHING
# =============================================================================


def _with_leaf(**leaf):
    return _package(
        services={
            'propertyDefinitions': {'echo.leaf': {'type': 'string', 'title': 'Leaf', **leaf}},
            'properties': ['echo.leaf'],
        }
    )


LONG_PATTERN = '^(?:' + '|'.join(f'item{index:02d}' for index in range(14)) + ')$'


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'leaf, refusal',
    [
        ({'reserved': {'values': ['a']}}, 'the reserved rule on "leaf" needs "values"'),
        ({'reserved': {'values': [], 'message': 'No.'}}, 'the reserved rule on "leaf" needs "values"'),
        ({'reserved': ['a']}, 'the reserved rule on "leaf" needs "values"'),
        ({'pattern': '([a-z'}, 'the pattern on "leaf" does not compile'),
        # Python's own limits, which it raises as other errors than re.error
        ({'pattern': 'a{4294967296}'}, r'the pattern on "leaf" does not compile \(the repetition number'),
        ({'pattern': '(' * 2000 + ')' * 2000}, r'the pattern on "leaf" does not compile \(maximum recursion'),
        ({'pattern': '(?a)(?u)x'}, r'the pattern on "leaf" does not compile \(ASCII and UNICODE flags'),
        ({'pattern': LONG_PATTERN}, f'the pattern on "leaf" is {len(LONG_PATTERN)} characters'),
        ({'pattern': LONG_PATTERN, 'patternDescription': ''}, 'the pattern on "leaf" is 103 characters'),
    ],
    ids=[
        'reserved-without-sentence',
        'reserved-without-values',
        'reserved-not-an-object',
        'pattern-does-not-compile',
        'pattern-repeat-over-the-limit',
        'pattern-nested-too-deep',
        'pattern-flags-that-exclude-each-other',
        'long-pattern-without-words',
        'long-pattern-with-empty-words',
    ],
)
async def test_a_field_rule_that_would_check_nothing_or_quote_a_wall_of_regex_is_refused(leaf, refusal):
    await _refused(_with_leaf(**leaf), f'services.json: {refusal}')


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'leaf',
    [
        {'reserved': {'values': ['a'], 'message': 'Key {keys} is reserved'}},
        {'pattern': '^[a-z]+$'},
        {'pattern': '^' + 'a' * 78 + '$'},
        {'pattern': LONG_PATTERN, 'patternDescription': 'must be one of the items'},
    ],
    ids=['reserved-with-sentence', 'short-pattern', 'pattern-of-80', 'long-pattern-with-words'],
)
async def test_a_field_rule_that_checks_and_says_so_is_stored(leaf):
    await _stored(_with_leaf(**leaf))


@pytest.mark.asyncio
async def test_an_enum_value_named_reserved_is_no_reserved_rule():
    """A reserved rule is read on a field only (rocketlib's config): a value of an enum may be named so."""
    mode = {
        'type': 'string',
        'title': 'Mode',
        'default': 'open',
        'enum': {'reserved': {'title': 'Kept', 'properties': ['echo.extra']}, 'open': {'title': 'Open'}},
    }
    field = {'type': 'string', 'title': 'Extra', 'default': 'x'}
    await _stored(
        _package(
            services={'propertyDefinitions': {'echo.mode': mode, 'echo.extra': field}, 'properties': ['echo.mode']}
        )
    )


@pytest.mark.asyncio
async def test_a_rule_on_a_field_of_an_enum_branch_is_checked():
    leaf = {'type': 'string', 'title': 'Leaf', 'reserved': {'values': ['a']}}
    mode = {'type': 'string', 'title': 'Mode', 'default': 'b', 'enum': {'b': {'title': 'B', 'properties': [leaf]}}}
    data = _package(services={'propertyDefinitions': {'echo.mode': mode}, 'properties': ['echo.mode']})

    await _refused(data, 'the reserved rule on "mode" needs "values"')


@pytest.mark.asyncio
async def test_a_rule_inside_an_array_item_is_checked_as_a_top_level_one():
    item = {'type': 'object', 'properties': {'name': {'type': 'string', 'pattern': '(('}}}
    data = _package(
        services={
            'propertyDefinitions': {'echo.list': {'type': 'array', 'title': 'List', 'items': item}},
            'properties': ['echo.list'],
        }
    )

    await _refused(data, 'the pattern on "name" does not compile')


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'leaf, refusal',
    [
        ({'reserved': {'values': ['a']}}, 'the reserved rule on "pair" needs "values"'),
        ({'pattern': '(('}, 'the pattern on "pair" does not compile'),
    ],
    ids=['reserved', 'pattern'],
)
async def test_a_rule_inside_a_list_is_checked_as_a_top_level_one(leaf, refusal):
    leaves = [{'type': 'string', **leaf}]
    data = _package(
        services={
            'propertyDefinitions': {'echo.pair': {'type': 'array', 'title': 'Pair', 'items': leaves}},
            'properties': ['echo.pair'],
        }
    )

    await _refused(data, refusal)


LANE = {'type': 'string', 'title': 'Lane'}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'field, key',
    [
        ({'name': 'laneName', 'type': 'string', 'title': 'Lane name', 'reserved': {'values': ['text']}}, 'laneName'),
        ({'base': 'echo.lane', 'reserved': {'values': ['text']}}, 'lane'),
    ],
    ids=['a-field-declared-in-place', 'a-base-with-a-rule-in-place'],
)
async def test_a_reserved_rule_declared_in_the_properties_list_is_checked(field, key):
    """The rule is read where every validate reads it: on the fields the engine resolved, not the authored ones."""
    data = _package(services={'propertyDefinitions': {'echo.lane': LANE}, 'properties': [field]})

    await _refused(data, f'the reserved rule on "{key}" needs "values"')


@pytest.mark.asyncio
async def test_a_reserved_rule_its_base_completes_is_stored():
    """The engine merges a field over its base, so the base's sentence completes the field's own values."""
    lane = {**LANE, 'reserved': {'values': ['text'], 'message': 'Lane {keys} is reserved'}}
    data = _package(
        services={
            'propertyDefinitions': {
                'echo.lane': lane,
                'echo.lane2': {'base': 'echo.lane', 'reserved': {'values': ['a']}},
            },
            'properties': ['echo.lane2'],
        }
    )

    await _stored(data)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'services',
    [
        {
            'propertyDefinitions': {
                'echo.globs': {
                    'type': 'array',
                    'title': 'Globs',
                    'default': [{'pattern': '*.pdf'}],
                    'items': {'type': 'object', 'properties': {'pattern': {'type': 'string', 'title': 'Glob'}}},
                }
            },
            'properties': ['echo.globs'],
        },
        {
            'propertyDefinitions': {'echo.leaf': {'type': 'string', 'title': 'Leaf'}},
            'properties': ['echo.leaf'],
            'test': {'profiles': ['default'], 'cases': [{'config': {'pattern': '*.pdf'}}]},
        },
        {
            'propertyDefinitions': {
                'echo.lane': {**LANE, 'pattern': '^a+$', 'patternDescription': 'must be a run of a'},
                'echo.lane2': {'base': 'echo.lane', 'pattern': LONG_PATTERN},
            },
            'properties': ['echo.lane2'],
        },
    ],
    ids=['a-list-default-holding-pattern', 'a-test-config-holding-pattern', 'a-long-pattern-its-base-describes'],
)
async def test_a_value_that_only_looks_like_a_rule_and_a_pattern_its_base_describes_are_stored(services):
    """Rules are read on the fields the engine resolved: a default or a test config is a value, not a field."""
    await _stored(_package(services=services))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'field, refusal',
    [
        ({'pattern': '(('}, 'the pattern on "apikey" does not compile'),
        ({'reserved': {'values': ['a']}}, 'the reserved rule on "apikey" needs "values"'),
    ],
    ids=['pattern', 'reserved'],
)
async def test_a_rule_on_a_field_of_the_credential_form_is_checked(served, field, refusal):
    await _refused(_with_credentials(_form(), {'echo.apikey': {**KEY, **field}}), f'services.json: {refusal}')


def _shipped(folder):
    """A node folder the engine walked (--nodes): its services.json, as an upload of the same node would carry it."""
    import pathlib

    root = pathlib.Path(__file__).resolve().parents[5] / 'nodes' / 'src' / 'nodes' / folder
    return json.loads((root / 'services.json').read_text())


@pytest.mark.asyncio
async def test_a_node_the_engine_has_from_its_folder_is_uploaded_and_checked_under_a_stand_in_name(served, monkeypatch):
    """
    A server started ``--nodes=<folder>`` has the node: the upload is checked under ``<node>.upload``, against the
    folder's form of its type, as ``task-containers.md`` has an operator upload it to use it in a task container.
    The folder here is one the platform does not seed (an upload may not take a seeded node's name).
    """
    from rocketlib import getServiceDefinition

    assert getServiceDefinition('rocketride.tool_pipedrive') is not None
    monkeypatch.setattr('ai.account.seed_nodes.seeded_node_ids', lambda: frozenset())
    services = {key: value for key, value in _shipped('tool_pipedrive').items() if key != 'icon'}
    services['path'] = 'nodes.rocketride__tool_pipedrive'
    conn = _conn(developer_id='rocketride')

    await _add(conn, _package(module='rocketride__tool_pipedrive', services=services))
    assert [entry['version'] for entry in await account.deployments_versions('org-1', 'rocketride.tool_pipedrive')] == [
        1
    ]

    services['credentials'] = {**services['credentials'], 'label': 'Not Pipedrive'}
    with pytest.raises(node_deploy.NodePackageInvalid, match='rocketride.tool_pipedrive.upload.*its label differs'):
        await _add(conn, _package(module='rocketride__tool_pipedrive', services=services))
    services['credentials'] = {**services['credentials'], 'when': {'nosuchkey': ['x']}}
    services['credentials'].pop('label')
    with pytest.raises(node_deploy.NodePackageInvalid, match='"credentials.when" names "nosuchkey"'):
        await _add(conn, _package(module='rocketride__tool_pipedrive', services=services))


def test_the_rules_are_checked_on_an_upload_only_and_on_the_definition_the_row_records():
    """A listing of stored rows reads the same summary without the upload rules, so no stored row drops out."""
    node = node_deploy.inspect_package(_with_leaf(pattern='(('), 'acme')
    other = json.loads(json.dumps(node['services']['services.json']))
    other['protocol'] = 'acme.other://'

    with pytest.raises(node_deploy.NodePackageInvalid, match='defines no service of protocol acme.echo://'):
        node_deploy.summary_record({**node, 'services': {'services.json': other}}, upload=True)
    with pytest.raises(node_deploy.NodePackageInvalid, match='does not compile'):
        node_deploy.summary_record(node, upload=True)
    assert node_deploy.summary_record(node)['summary']
