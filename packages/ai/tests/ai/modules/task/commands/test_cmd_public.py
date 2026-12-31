"""
Unit tests for ai.modules.task.commands.cmd_public.PublicCommands.

PublicCommands routes ``rrext_public_*`` commands that bypass the auth
gate. The probe handler is the replacement for the former
``auth { infoOnly: true }`` short-circuit and returns server metadata
(version, capabilities, platform, public apps) without requiring a
prior auth handshake.

Tests bypass the mixin's no-op ``__init__`` via ``__new__`` and seed
only the attributes the handler under test reads.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from ai.account import account as live_account
from ai.modules.shell import data_sources, public_pages
from ai.modules.task.commands import cmd_public
from ai.modules.task.commands.cmd_public import PublicCommands


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_conn(*, server=None):
    """
    Build a PublicCommands instance with __init__ bypassed.

    Only ``_server`` and the ``build_response`` helper are seeded — the
    probe handler does not touch any other attribute.

    Args:
        server: optional TaskServer-shaped stub. A default ``MagicMock`` is
            used when None is passed.

    Returns:
        PublicCommands: a test-ready instance whose interactions can be
            inspected on its attributes.
    """
    conn = PublicCommands.__new__(PublicCommands)
    conn._server = server or MagicMock()
    conn.build_response = MagicMock(side_effect=lambda req, body=None: {'type': 'response', 'body': body})
    return conn


# ---------------------------------------------------------------------------
# on_rrext_public_probe
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_on_rrext_public_probe_returns_server_info_without_authenticating(monkeypatch):
    """
    Probe returns version + capabilities + platform + public apps in a single
    response. The handler does not consult ``_authenticated``, so the same
    response is produced for authenticated and unauthenticated callers alike.
    """
    monkeypatch.setattr(cmd_public, 'getVersion', lambda: '9.9.9')

    account = SimpleNamespace(
        capabilities={'feature': True},
        get_public_apps=AsyncMock(return_value=[{'id': 'app-1'}]),
    )
    server = MagicMock()
    server._server = SimpleNamespace(account=account)

    conn = _make_conn(server=server)
    result = await PublicCommands.on_rrext_public_probe(conn, {'command': 'rrext_public_probe'})

    assert result['type'] == 'response'
    body = result['body']
    assert body['version'] == '9.9.9'
    # The wire protocol major rides beside the version: it decides compatibility
    assert body['protocol'] == 2
    assert body['capabilities'] == {'feature': True}
    assert 'platform' in body  # sys.platform is OS-dependent; existence is enough
    assert body['apps'] == [{'id': 'app-1'}]
    account.get_public_apps.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize('available, features', [(True, ['submit', 'custom_nodes']), (False, ['submit'])])
async def test_probe_names_custom_nodes_only_where_the_server_runs_them(available, features):
    server = MagicMock(custom_nodes_available=lambda: available)
    server._server = SimpleNamespace(
        account=SimpleNamespace(capabilities=[], get_public_apps=AsyncMock(return_value=[]))
    )
    result = await PublicCommands.on_rrext_public_probe(_make_conn(server=server), {})
    assert result['body']['features'] == features


def _probe_over(answers, monkeypatch):
    """``(probe, account)``: each registry read takes the next of ``answers``; probe() returns the app list."""
    monkeypatch.setattr(cmd_public, 'getVersion', lambda: '9.9.9')
    account = SimpleNamespace(capabilities=[], get_public_apps=AsyncMock(side_effect=answers))
    server = MagicMock()
    server._server = SimpleNamespace(account=account)
    conn = _make_conn(server=server)

    async def probe():
        return (await PublicCommands.on_rrext_public_probe(conn, {}))['body']['apps']

    return probe, account


@pytest.mark.asyncio
async def test_probe_reads_the_public_apps_once_and_gives_each_caller_its_own_copy(monkeypatch):
    probe, account = _probe_over([[{'id': 'a', 'tags': []}], [{'id': 'b'}]], monkeypatch)

    first, second = await asyncio.gather(probe(), probe())
    first[0]['tags'].append('changed by a caller')

    assert second == await probe() == [{'id': 'a', 'tags': []}]
    assert account.get_public_apps.await_count == 1

    monkeypatch.setattr(data_sources, 'PUBLIC_APPS_SECONDS', 0)
    assert await probe() == [{'id': 'b'}]


@pytest.mark.asyncio
async def test_probe_reads_again_once_a_version_it_named_is_refused(monkeypatch):
    """Another process moved the app on: the old version is a 404, so the held list must not outlive the first one."""
    old, new = [{'id': 'a', 'registryVersion': 7}], [{'id': 'a', 'registryVersion': 8}]
    probe, _ = _probe_over([old, new], monkeypatch)
    assert await probe() == old
    data_sources.drop_public_apps_naming('a', 7)
    assert await probe() == old, 'a list just read stands, so repeated refusals cannot force a walk each'
    monkeypatch.setattr(data_sources, 'REFUSAL_SECONDS', 0)
    data_sources.drop_public_apps_naming('a', 99)
    assert await probe() == old
    data_sources.drop_public_apps_naming('a', 7)
    assert await probe() == new


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'change',
    [lambda: public_pages.app_changed('acme.app'), lambda: data_sources.invalidate('plans')],
    ids=['deployment', 'price'],
)
async def test_probe_shows_a_deployment_or_price_change_at_once(monkeypatch, change):
    probe, _ = _probe_over([[{'id': 'old'}], [{'id': 'new'}]], monkeypatch)
    assert await probe() == [{'id': 'old'}]
    change()
    assert await probe() == [{'id': 'new'}]


@pytest.mark.asyncio
async def test_probe_keeps_neither_a_failed_nor_an_empty_app_list(monkeypatch):
    """A registry that did not answer reads as an empty list: it must not blank the site for a minute."""
    probe, _ = _probe_over([RuntimeError('down'), [], [{'id': 'a'}]], monkeypatch)
    with pytest.raises(RuntimeError):
        await probe()
    assert await probe() == []
    assert await probe() == [{'id': 'a'}]


@pytest.mark.asyncio
async def test_probe_does_not_keep_a_list_missing_an_app_it_could_not_read(monkeypatch):
    """One failed artifact read leaves its app out of that answer only: the next probe reads again."""
    rows = [
        {
            'appId': app_id,
            'version': 1,
            'orgId': 'local',
            'state': 'enabled',
            'audience': {'type': 'public', 'id': ''},
            'artifactState': 'ready',
            'artifactBuild': 'ok',
        }
        for app_id in ('acme.site', 'acme.other')
    ]
    artifact = {'kind': 'app', 'appVersion': '1.0.0'}
    reads = AsyncMock(side_effect=[RuntimeError('storage blip'), artifact, artifact, artifact])
    monkeypatch.setattr(live_account, 'publish_list', AsyncMock(return_value=rows), raising=False)
    monkeypatch.setattr(live_account, 'deployments_artifact', reads, raising=False)
    probe, _ = _probe_over(live_account.get_public_apps, monkeypatch)

    assert [app['id'] for app in await probe()] == ['acme.other']
    assert [app['id'] for app in await probe()] == ['acme.site', 'acme.other']
    await probe()
    assert reads.await_count == 4, 'a complete list is held'


@pytest.mark.asyncio
async def test_on_rrext_public_probe_includes_stripe_key_when_configured(monkeypatch):
    """
    A configured RR_STRIPE_PUBLISHABLE_KEY is advertised on the probe so
    clients can initialise Stripe with the key matching this server's
    Stripe account instead of a value baked into their bundles.
    """
    monkeypatch.setattr(cmd_public, 'getVersion', lambda: '9.9.9')
    monkeypatch.setenv('RR_STRIPE_PUBLISHABLE_KEY', 'pk_test_probe')

    account = SimpleNamespace(capabilities=[], get_public_apps=AsyncMock(return_value=[]))
    server = MagicMock()
    server._server = SimpleNamespace(account=account)

    conn = _make_conn(server=server)
    result = await PublicCommands.on_rrext_public_probe(conn, {'command': 'rrext_public_probe'})

    assert result['body']['stripePublishableKey'] == 'pk_test_probe'


@pytest.mark.asyncio
async def test_on_rrext_public_probe_omits_stripe_key_when_unset(monkeypatch):
    """
    Servers without billing (OSS, unset env) omit the field entirely rather
    than sending an empty string.
    """
    monkeypatch.setattr(cmd_public, 'getVersion', lambda: '9.9.9')
    monkeypatch.delenv('RR_STRIPE_PUBLISHABLE_KEY', raising=False)

    account = SimpleNamespace(capabilities=[], get_public_apps=AsyncMock(return_value=[]))
    server = MagicMock()
    server._server = SimpleNamespace(account=account)

    conn = _make_conn(server=server)
    result = await PublicCommands.on_rrext_public_probe(conn, {'command': 'rrext_public_probe'})

    assert 'stripePublishableKey' not in result['body']


@pytest.mark.asyncio
async def test_on_rrext_public_probe_omits_posthog_when_host_unset(monkeypatch):
    """
    A key without RR_POSTHOG_HOST serves no telemetry config at all: the host
    is never defaulted, so a self-hosted engine that only copied a key does
    not route its users' events through the managed analytics proxy.
    """
    monkeypatch.setattr(cmd_public, 'getVersion', lambda: '9.9.9')
    monkeypatch.setenv('RR_POSTHOG_PUBLISHABLE_KEY', 'phc_test_probe')
    monkeypatch.delenv('RR_POSTHOG_HOST', raising=False)

    account = SimpleNamespace(capabilities=[], get_public_apps=AsyncMock(return_value=[]))
    server = MagicMock()
    server._server = SimpleNamespace(account=account)

    conn = _make_conn(server=server)
    result = await PublicCommands.on_rrext_public_probe(conn, {'command': 'rrext_public_probe'})

    assert 'posthogPublishableKey' not in result['body']
    assert 'posthogHost' not in result['body']


@pytest.mark.asyncio
async def test_on_rrext_public_probe_includes_posthog_config_when_configured(monkeypatch):
    """
    A configured RR_POSTHOG_PUBLISHABLE_KEY is advertised on the probe with
    its host, so browsers initialise telemetry with the key matching this
    environment instead of a value baked into app bundles.
    """
    monkeypatch.setattr(cmd_public, 'getVersion', lambda: '9.9.9')
    monkeypatch.setenv('RR_POSTHOG_PUBLISHABLE_KEY', 'phc_test_probe')
    monkeypatch.setenv('RR_POSTHOG_HOST', 'https://e.rocketride.ai')

    account = SimpleNamespace(capabilities=[], get_public_apps=AsyncMock(return_value=[]))
    server = MagicMock()
    server._server = SimpleNamespace(account=account)

    conn = _make_conn(server=server)
    result = await PublicCommands.on_rrext_public_probe(conn, {'command': 'rrext_public_probe'})

    assert result['body']['posthogPublishableKey'] == 'phc_test_probe'
    assert result['body']['posthogHost'] == 'https://e.rocketride.ai'


@pytest.mark.asyncio
async def test_on_rrext_public_probe_posthog_host_passes_through_when_configured(monkeypatch):
    """A configured RR_POSTHOG_HOST is served verbatim; there is no fallback address."""
    monkeypatch.setattr(cmd_public, 'getVersion', lambda: '9.9.9')
    monkeypatch.setenv('RR_POSTHOG_PUBLISHABLE_KEY', 'phc_test_probe')
    monkeypatch.setenv('RR_POSTHOG_HOST', 'https://e.staging.example.test')

    account = SimpleNamespace(capabilities=[], get_public_apps=AsyncMock(return_value=[]))
    server = MagicMock()
    server._server = SimpleNamespace(account=account)

    conn = _make_conn(server=server)
    result = await PublicCommands.on_rrext_public_probe(conn, {'command': 'rrext_public_probe'})

    assert result['body']['posthogHost'] == 'https://e.staging.example.test'


@pytest.mark.asyncio
async def test_on_rrext_public_probe_omits_posthog_when_unset(monkeypatch):
    """
    Servers without telemetry (OSS, unset env) omit both fields entirely —
    telemetry is structurally off, and the host is meaningless without a key.
    """
    monkeypatch.setattr(cmd_public, 'getVersion', lambda: '9.9.9')
    monkeypatch.delenv('RR_POSTHOG_PUBLISHABLE_KEY', raising=False)
    monkeypatch.setenv('RR_POSTHOG_HOST', 'https://e.rocketride.ai')

    account = SimpleNamespace(capabilities=[], get_public_apps=AsyncMock(return_value=[]))
    server = MagicMock()
    server._server = SimpleNamespace(account=account)

    conn = _make_conn(server=server)
    result = await PublicCommands.on_rrext_public_probe(conn, {'command': 'rrext_public_probe'})

    assert 'posthogPublishableKey' not in result['body']
    assert 'posthogHost' not in result['body']


@pytest.mark.asyncio
async def test_on_rrext_public_probe_refuses_non_project_posthog_key(monkeypatch):
    """
    A misconfigured personal/server key (phx_*, or any non-phc_ value) must
    never reach every browser — the probe omits both fields rather than
    publishing a credential.
    """
    monkeypatch.setattr(cmd_public, 'getVersion', lambda: '9.9.9')
    monkeypatch.setenv('RR_POSTHOG_PUBLISHABLE_KEY', 'phx_personal_api_key')

    account = SimpleNamespace(capabilities=[], get_public_apps=AsyncMock(return_value=[]))
    server = MagicMock()
    server._server = SimpleNamespace(account=account)

    conn = _make_conn(server=server)
    result = await PublicCommands.on_rrext_public_probe(conn, {'command': 'rrext_public_probe'})

    assert 'posthogPublishableKey' not in result['body']
    assert 'posthogHost' not in result['body']


@pytest.mark.asyncio
async def test_on_rrext_public_probe_endpoints_default_to_origin(monkeypatch):
    """
    The endpoints block is ALWAYS present with BOTH keys — clients never
    branch on absence. With neither RR_*_ORIGIN variable set, both values
    are the literal 'origin' ("the address you probed me at").
    """
    monkeypatch.setattr(cmd_public, 'getVersion', lambda: '9.9.9')
    monkeypatch.delenv('RR_BACKEND_ORIGIN', raising=False)
    monkeypatch.delenv('RR_FRONTEND_ORIGIN', raising=False)

    account = SimpleNamespace(capabilities=[], get_public_apps=AsyncMock(return_value=[]))
    server = MagicMock()
    server._server = SimpleNamespace(account=account)

    conn = _make_conn(server=server)
    result = await PublicCommands.on_rrext_public_probe(conn, {'command': 'rrext_public_probe'})

    assert result['body']['endpoints'] == {'api': 'origin', 'ui': 'origin'}


@pytest.mark.asyncio
async def test_on_rrext_public_probe_endpoints_carry_configured_origins(monkeypatch):
    """
    Configured RR_BACKEND_ORIGIN / RR_FRONTEND_ORIGIN pass through as
    absolute URLs — the CDN-split shape where the API lives somewhere other
    than the address the UI is served from.
    """
    monkeypatch.setattr(cmd_public, 'getVersion', lambda: '9.9.9')
    monkeypatch.setenv('RR_BACKEND_ORIGIN', 'https://api.example.test')
    monkeypatch.setenv('RR_FRONTEND_ORIGIN', 'https://app.example.test')

    account = SimpleNamespace(capabilities=[], get_public_apps=AsyncMock(return_value=[]))
    server = MagicMock()
    server._server = SimpleNamespace(account=account)

    conn = _make_conn(server=server)
    result = await PublicCommands.on_rrext_public_probe(conn, {'command': 'rrext_public_probe'})

    assert result['body']['endpoints'] == {
        'api': 'https://api.example.test',
        'ui': 'https://app.example.test',
    }


# ---------------------------------------------------------------------------
# Constructor (no-op)
# ---------------------------------------------------------------------------


def test_public_commands_init_is_noop():
    """The mixin's __init__ accepts the standard arguments without setting state."""
    instance = PublicCommands.__new__(PublicCommands)
    PublicCommands.__init__(instance, connection_id=1, server=None, transport=None)


# ---------------------------------------------------------------------------
# on_rrext_public_catalog — kind 'pipe' (the pipe picker's feed, plan 3.6)
# ---------------------------------------------------------------------------


def _catalog_conn(account_info=None):
    """A PublicCommands instance with a caller and both response builders seeded."""
    conn = _make_conn()
    conn._account_info = account_info
    conn.build_error = MagicMock(side_effect=lambda req, message: {'type': 'error', 'message': message})
    return conn


def _catalog_request(**arguments):
    """One rrext_public_catalog request."""
    return {'command': 'rrext_public_catalog', 'arguments': arguments}


@pytest.mark.asyncio
async def test_catalog_without_a_kind_is_the_app_catalog(monkeypatch):
    """No kind (and kind 'app') delegates to the account layer unchanged."""
    handle_public = AsyncMock(return_value={'type': 'response', 'body': {'apps': []}})
    monkeypatch.setattr(cmd_public.account, 'handle_public', handle_public, raising=False)
    conn = _catalog_conn()

    await PublicCommands.on_rrext_public_catalog(conn, _catalog_request())
    await PublicCommands.on_rrext_public_catalog(conn, _catalog_request(kind='app'))

    assert handle_public.await_count == 2


@pytest.mark.asyncio
async def test_catalog_refuses_an_unknown_kind():
    """A kind the verb does not browse is refused by name."""
    result = await PublicCommands.on_rrext_public_catalog(_catalog_conn(), _catalog_request(kind='node'))
    assert result['type'] == 'error' and "'node'" in result['message']


@pytest.mark.asyncio
async def test_pipe_catalog_needs_a_signed_in_caller(monkeypatch):
    """An anonymous connection lists no pipes and searches no store."""
    own = AsyncMock()
    monkeypatch.setattr('ai.account.pipe_deploy.own_pipe_publications', own)
    for args in ({'kind': 'pipe'}, {'kind': 'pipe', 'search': 'doc'}):
        result = await PublicCommands.on_rrext_public_catalog(_catalog_conn(), _catalog_request(**args))
        assert result == {'type': 'error', 'message': 'Sign in to list pipelines'}
    own.assert_not_awaited()


@pytest.mark.asyncio
async def test_pipe_catalog_lists_own_publications_without_a_term_and_searches_the_store_with_one(monkeypatch):
    """Blank search = the caller's own rungs; a term = the store search; the page is sliced here."""
    caller = SimpleNamespace(userId='u-1')
    own_rows = [{'id': f'acme.p{i}', 'rung': 'team'} for i in range(5)]
    own = AsyncMock(return_value=own_rows)
    search = AsyncMock(return_value=[{'id': 'zeta.docBrain', 'rung': 'public'}])
    monkeypatch.setattr('ai.account.pipe_deploy.own_pipe_publications', own)
    monkeypatch.setattr('ai.account.pipe_deploy.search_public_pipes', search)
    conn = _catalog_conn(caller)

    page = await PublicCommands.on_rrext_public_catalog(
        conn, _catalog_request(kind='pipe', search='  ', offset=1, limit=2)
    )
    assert page['body'] == {'apps': own_rows[1:3], 'total': 5, 'offset': 1, 'limit': 2}
    own.assert_awaited_once_with(cmd_public.account, caller)
    search.assert_not_awaited()

    found = await PublicCommands.on_rrext_public_catalog(conn, _catalog_request(kind='pipe', search='doc'))
    assert found['body'] == {'apps': [{'id': 'zeta.docBrain', 'rung': 'public'}], 'total': 1, 'offset': 0, 'limit': 20}
    search.assert_awaited_once_with(cmd_public.account, caller, 'doc')


@pytest.mark.asyncio
async def test_pipe_catalog_refuses_malformed_arguments():
    """A non-string term and non-integer paging are refused by name."""
    conn = _catalog_conn(SimpleNamespace(userId='u-1'))
    bad_search = await PublicCommands.on_rrext_public_catalog(conn, _catalog_request(kind='pipe', search=['doc']))
    assert bad_search['message'] == 'search must be a string'
    bad_page = await PublicCommands.on_rrext_public_catalog(conn, _catalog_request(kind='pipe', limit='many'))
    assert bad_page['message'] == 'offset and limit must be integers'


# ---------------------------------------------------------------------------
# on_rrext_public_catalog — kind 'search' (the MCP search tool's mode, MCP plan 4.2)
# ---------------------------------------------------------------------------

from ai.account.audience import audience_fields, audience_of_fields  # noqa: E402
from ai.modules.task import catalog_search  # noqa: E402
from ai.modules.task.catalog_search import FUNCTIONS_AUDIENCE, function_row_id, pipe_row_id  # noqa: E402

ORG_A, ORG_B = 'org-a', 'org-b'
DEVELOPERS = {'acme': ORG_A, 'zeta': ORG_B}

# (registry name, audience, binding state, review state): org A publishes to every audience
# of its own, org B to its team and the store
PUBLISHED = [
    ('acme.mineTool', '=user/alice', 'enabled', 'private'),
    ('acme.sharedTool', '=user/alice', 'enabled', 'private'),
    ('acme.sharedTool', f'=org/{ORG_A}', 'enabled', 'private'),
    ('acme.alphaTool', '=team/alpha', 'enabled', 'private'),
    ('acme.betaTool', '=team/beta', 'enabled', 'private'),
    ('acme.orgTool', f'=org/{ORG_A}', 'enabled', 'private'),
    ('acme.offTool', f'=org/{ORG_A}', 'disabled', 'private'),
    ('zeta.gammaTool', '=team/gamma', 'enabled', 'private'),
    ('zeta.publicTool', '@public', 'enabled', 'ready'),
    ('zeta.reviewTool', '@public', 'enabled', 'submit'),
]

# The index, best match first. Rows that must not count rank above the ones that do.
INDEX = [
    pipe_row_id('acme.goneTool', f'=org/{ORG_A}'),  # removed after it was indexed
    pipe_row_id('acme.offTool', f'=org/{ORG_A}'),  # switched off after it was indexed
    pipe_row_id('acme.sharedTool', f'=org/{ORG_A}'),  # alice is answered by her own @me version
    function_row_id('fs_read'),
    pipe_row_id('acme.mineTool', '=user/alice'),
    pipe_row_id('acme.sharedTool', '=user/alice'),
    pipe_row_id('acme.alphaTool', '=team/alpha'),
    pipe_row_id('acme.betaTool', '=team/beta'),
    pipe_row_id('acme.orgTool', f'=org/{ORG_A}'),
    pipe_row_id('zeta.gammaTool', '=team/gamma'),
    pipe_row_id('zeta.reviewTool', '@public'),  # in review: the store serves only a ready version
    pipe_row_id('zeta.publicTool', '@public'),
]


def _member(user, org, teams, endpoints=None):
    """A signed-in caller of ``org`` in ``teams``, in that team order."""
    developer = next(d for d, o in DEVELOPERS.items() if o == org)
    return SimpleNamespace(
        userId=user,
        endpoints=endpoints,
        teamOrder=list(teams),
        organization={'id': org, 'developerId': developer, 'teams': [{'id': t, 'name': t.title()} for t in teams]},
    )


CALLERS = {
    'alice': _member('alice', ORG_A, ['alpha', 'beta']),
    'bob': _member('bob', ORG_A, ['beta']),
    'carol': _member('carol', ORG_B, ['gamma']),
    # alice's key, frozen to Alpha and scoped to two pipes
    'alice_alpha': _member('alice', ORG_A, ['alpha'], endpoints=['acme.alphaTool.*', 'acme.sharedTool.*']),
    # signed in, in no org
    'root': SimpleNamespace(userId='root', endpoints=None, teamOrder=[], organization={}),
}


def _org_of_name(name):
    return DEVELOPERS[name.split('.')[0]]


def _publish_world(monkeypatch):
    """Point the account singleton's publish table and registry at PUBLISHED; every version is listed."""

    async def publish_of_app(org_id, kind, project_id):
        return [
            {'kind': 'pipe', 'audience': audience_fields(slot), 'version': 1, 'state': state, 'artifactState': review}
            for name, slot, state, review in PUBLISHED
            if name == project_id and _org_of_name(name) == org_id
        ]

    async def publish_list(org_id, kind, audiences):
        wanted = [audience_of_fields(a) for a in audiences]
        return [
            {
                'orgId': org_id,
                'projectId': name,
                'appId': name,
                'kind': 'pipe',
                'audience': audience_fields(slot),
                'version': 1,
                'state': state,
                'artifactState': review,
                'snapshot': {'name': name.split('.')[1]},
            }
            for name, slot, state, review in PUBLISHED
            if slot in wanted and _org_of_name(name) == org_id
        ]

    async def deployments_versions(org_id, name):
        return [{'version': 1, 'metadata': {'manifest': {'mode': 'free', 'name': name.split('.')[1]}}}]

    async def get_org_of_developer_id(developer):
        return DEVELOPERS.get(developer)

    for attr, fn in (
        ('publish_of_app', publish_of_app),
        ('publish_list', publish_list),
        ('deployments_versions', deployments_versions),
        ('get_org_of_developer_id', get_org_of_developer_id),
        ('catalog_costs', AsyncMock(return_value={})),
    ):
        monkeypatch.setattr(cmd_public.account, attr, fn, raising=False)


class _SearchPipeline:
    """
    The search pipeline behind the SDK client: the index rows whose audience the question names, best first.

    ``meaning`` is the similarity score of the best row in the meaning list (each later row 0.01 lower), or
    None when every row matched by its words only.
    """

    def __init__(self, fail=None, meaning=0.6):
        self.questions = []
        self.fail = fail
        self.meaning = meaning

    def client(self, uri, auth, env=None):
        pipeline = self

        class _Client:
            async def connect(self):
                pass

            async def disconnect(self):
                pass

            async def chat(self, token, question):
                pipeline.questions.append((token, auth, question))
                # A question without parents searches every audience: no caller may ever send one
                assert question.filter is not None and question.filter.parents is not None
                if pipeline.fail:
                    raise pipeline.fail
                parents = question.filter.parents
                rows = [
                    i
                    for i in INDEX
                    if (FUNCTIONS_AUDIENCE if i.startswith('function:') else i.split('|')[1]) in parents
                ]
                near = pipeline.meaning is not None
                documents = [
                    {
                        'page_content': f'README of {row}',
                        'score': round(1 / (rank + 1), 3),
                        'metadata': {
                            'objectId': row,
                            'parent': FUNCTIONS_AUDIENCE if row.startswith('function:') else row.split('|')[1],
                            'keywordRank': rank + 1,
                            'meaningRank': rank + 1 if near else None,
                            'meaningScore': pipeline.meaning - rank / 100 if near else None,
                        },
                    }
                    for rank, row in enumerate(rows)
                ]
                return {'documents': documents[: question.filter.limit]}

        return _Client()


def _hosted(monkeypatch, pipeline):
    """A hosted engine: a search pipeline and its RocketRide key are configured."""
    import rocketride

    monkeypatch.setenv('RR_MCP_SEARCH_PIPE', 'rocketride.mcpSearch')
    monkeypatch.setenv('RR_MCP_SEARCH_KEY', 'rr_platform_key')
    monkeypatch.setattr(rocketride, 'RocketRideClient', pipeline.client)
    _publish_world(monkeypatch)


async def _search(caller, **arguments):
    """One search as ``caller``; the found names in order, and the body."""
    found = await PublicCommands.on_rrext_public_catalog(
        _catalog_conn(CALLERS[caller]), _catalog_request(kind='search', **arguments)
    )
    assert found['type'] == 'response', found
    body = found['body']
    return [hit.get('pipe') or hit['name'] for hit in body['results']], body


@pytest.mark.asyncio
async def test_search_shows_each_caller_only_what_it_can_reach_counts_included(monkeypatch):
    """Two orgs, two teams, every audience and a scoped key: each list and its count hold exactly what the caller reaches."""
    _hosted(monkeypatch, _SearchPipeline())
    expected = {
        'alice': [
            'fs_read',
            'acme.mineTool',
            'acme.sharedTool',
            'acme.alphaTool',
            'acme.betaTool',
            'acme.orgTool',
            'zeta.publicTool',
        ],
        'bob': ['acme.sharedTool', 'fs_read', 'acme.betaTool', 'acme.orgTool', 'zeta.publicTool'],
        'carol': ['fs_read', 'zeta.gammaTool', 'zeta.publicTool'],
        'alice_alpha': ['fs_read', 'acme.sharedTool', 'acme.alphaTool'],
        'root': ['fs_read', 'zeta.publicTool'],
    }
    for caller, names in expected.items():
        found, body = await _search(caller, query='invoices', count=20)
        assert found == names, caller
        assert body['count'] == len(names) and body['match'] == 'hybrid', caller
    # A pipe hit is its Catalog entry at the rung that answers, ranked
    _, body = await _search('alice', query='invoices', count=20)
    shared = next(hit for hit in body['results'] if hit.get('pipe') == 'acme.sharedTool')
    assert (shared['kind'], shared['rung'], shared['score']) == ('pipe', 'personal', round(1 / 6, 3))


@pytest.mark.asyncio
async def test_hits_that_fail_the_recheck_never_count_toward_count(monkeypatch):
    """A removed, switched-off or other-audience row ranked first is skipped, and count fills from the hits that pass."""
    _hosted(monkeypatch, _SearchPipeline())
    found, body = await _search('alice', query='invoices', count=2)
    assert found == ['fs_read', 'acme.mineTool'] and body['count'] == 2
    found, body = await _search('bob', query='invoices', count=1)
    assert found == ['acme.sharedTool'] and body['count'] == 1


@pytest.mark.asyncio
async def test_the_audience_filter_comes_from_the_session_and_is_always_sent(monkeypatch):
    """Every question carries the session's audiences; a request can't widen them; no audiences, no search."""
    pipeline = _SearchPipeline()
    _hosted(monkeypatch, pipeline)
    await _search('bob', query='invoices', parents=['=team/gamma'], audiences=['=team/gamma'], filter={'parents': None})
    await _search('alice_alpha', query='invoices', count=3)
    await _search('root', query='invoices')
    sent = [(token, auth, q.filter.parents, q.filter.limit) for token, auth, q in pipeline.questions]
    assert sent == [
        (
            'rocketride.mcpSearch',
            'rr_platform_key',
            ['=user/bob', '=team/beta', f'=org/{ORG_A}', '@public', '@functions'],
            25,
        ),
        (
            'rocketride.mcpSearch',
            'rr_platform_key',
            ['=user/alice', '=team/alpha', f'=org/{ORG_A}', '@public', '@functions'],
            15,
        ),
        ('rocketride.mcpSearch', 'rr_platform_key', ['@public', '@functions'], 25),
    ]

    pipeline.questions.clear()
    assert await catalog_search.query_index('ws://engine', 'rocketride.mcpSearch', [], 'invoices', 5) == []
    assert pipeline.questions == []


@pytest.mark.asyncio
async def test_a_search_whose_best_meaning_match_is_under_the_floor_finds_nothing(monkeypatch):
    """The relevance floor: no row close enough in meaning, nothing found; keyword-only hits never carry a search."""
    monkeypatch.delenv(catalog_search.MIN_SCORE_ENV, raising=False)
    floor = catalog_search.DEFAULT_MIN_SCORE
    # Just under the default floor: nothing, and nothing counted
    _hosted(monkeypatch, _SearchPipeline(meaning=floor - 0.001))
    found, body = await _search('alice', query='what is the weather in Paris', count=20)
    assert (found, body['count'], body['match']) == ([], 0, 'hybrid')
    # Every row matched by its words alone: nothing
    _hosted(monkeypatch, _SearchPipeline(meaning=None))
    found, body = await _search('alice', query='what is the weather in Paris', count=20)
    assert (found, body['count']) == ([], 0)
    # At the floor: the whole merged list, keyword-ranked rows under the floor included
    _hosted(monkeypatch, _SearchPipeline(meaning=floor))
    found, body = await _search('alice', query='invoices', count=20)
    assert found[:2] == ['fs_read', 'acme.mineTool'] and body['count'] == len(found) == 7


@pytest.mark.asyncio
async def test_the_relevance_floor_is_a_setting(monkeypatch):
    """RR_MCP_SEARCH_MIN_SCORE moves the floor; 0 turns it off; a value that is not a number keeps the default."""
    _hosted(monkeypatch, _SearchPipeline(meaning=0.5))
    monkeypatch.setenv(catalog_search.MIN_SCORE_ENV, '0.55')
    assert (await _search('alice', query='invoices'))[0] == []
    monkeypatch.setenv(catalog_search.MIN_SCORE_ENV, '0.45')
    assert (await _search('alice', query='invoices'))[0][0] == 'fs_read'
    _hosted(monkeypatch, _SearchPipeline(meaning=None))
    monkeypatch.setenv(catalog_search.MIN_SCORE_ENV, '0')
    assert (await _search('alice', query='invoices'))[0][0] == 'fs_read'
    for text, value in (
        ('', catalog_search.DEFAULT_MIN_SCORE),
        ('high', catalog_search.DEFAULT_MIN_SCORE),
        ('nan', catalog_search.DEFAULT_MIN_SCORE),
        (' 0.42 ', 0.42),
        ('-1', -1.0),
    ):
        monkeypatch.setenv(catalog_search.MIN_SCORE_ENV, text)
        assert catalog_search.min_score() == value, text


def test_the_floor_reads_each_rows_meaning_score():
    """Some row at or above the floor passes; rows with no meaning score, or under it, do not."""
    row = lambda **meta: {'metadata': {'objectId': 'function:fs_read', **meta}}  # noqa: E731
    assert catalog_search.relevant([row(meaningScore=None, meaningRank=None), row(meaningScore=0.31)], 0.3)
    assert not catalog_search.relevant([row(meaningScore=0.29, meaningRank=1), row(keywordRank=1)], 0.3)
    assert catalog_search.relevant([], 0) and not catalog_search.relevant([], 0.3)


@pytest.mark.asyncio
async def test_self_hosted_search_matches_the_callers_own_pipes_by_keyword(monkeypatch):
    """No search pipeline: the caller's own serving pipes holding the query's words, most first; never the store."""
    import rocketride

    monkeypatch.delenv('RR_MCP_SEARCH_PIPE', raising=False)
    monkeypatch.setattr(
        rocketride, 'RocketRideClient', MagicMock(side_effect=AssertionError('no index on a self-hosted engine'))
    )
    _publish_world(monkeypatch)

    found, body = await _search('alice', query='ALPHA')
    assert found == ['acme.alphaTool'] and body['match'] == 'keyword' and body['count'] == 1
    found, _ = await _search('alice', query='tool', count=20)
    assert sorted(found) == ['acme.alphaTool', 'acme.betaTool', 'acme.mineTool', 'acme.orgTool', 'acme.sharedTool']
    found, _ = await _search('bob', query='tool', count=2)
    assert found == ['acme.betaTool', 'acme.orgTool']
    # Word by word: no field holds "the alpha tools", and the pipe holding both words comes first
    found, body = await _search('alice', query='the alpha tools', count=3)
    assert found == ['acme.alphaTool', 'acme.mineTool', 'acme.sharedTool']
    assert [hit['score'] for hit in body['results']] == [2, 1, 1]


@pytest.mark.asyncio
async def test_search_refuses_bad_requests_and_hides_why_the_index_failed(monkeypatch):
    """Anonymous callers and bad arguments are refused by name; an index failure says only that search is unavailable."""
    _hosted(monkeypatch, _SearchPipeline(fail=RuntimeError('rr_platform_key rejected by rocketride.mcpSearch')))
    anonymous = await PublicCommands.on_rrext_public_catalog(
        _catalog_conn(), _catalog_request(kind='search', query='x')
    )
    assert anonymous['message'] == 'Sign in to search'
    conn = _catalog_conn(CALLERS['alice'])
    for arguments, message in (
        ({'query': '  '}, 'query must be a non-empty string'),
        ({'query': 3}, 'query must be a non-empty string'),
        ({'query': 'x', 'count': 0}, 'count must be an integer from 1 to 20'),
        ({'query': 'x', 'count': 21}, 'count must be an integer from 1 to 20'),
        ({'query': 'x', 'count': True}, 'count must be an integer from 1 to 20'),
    ):
        refused = await PublicCommands.on_rrext_public_catalog(conn, _catalog_request(kind='search', **arguments))
        assert refused['message'] == message, arguments
    failed = await PublicCommands.on_rrext_public_catalog(conn, _catalog_request(kind='search', query='invoices'))
    assert failed == {'type': 'error', 'message': 'Search is unavailable right now'}
