# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The node store: one request's nodes resolved from the rail, a version expanded once, the credential declarations."""

import base64
import contextvars
from collections import OrderedDict

import pytest
import rocketlib

from ai.account import node_deploy
from ai.modules.task import node_store

X_SVG = '<svg id="x"/>'
X_ICON = 'data:image/svg+xml;base64,' + base64.b64encode(X_SVG.encode()).decode()

# An authored definition, as a seeded node's dist/ file and an uploaded node's row hold it
SEEDED_DEFINITION = {'protocol': 'provider_x://', 'title': 'X', 'icon': 'x.svg', 'maximum': 1.0}
UPLOADED_DEFINITION = {'protocol': 'acme.echo://', 'title': 'Echo', 'icon': 'echo.svg', 'path': 'nodes.acme__echo'}

# What the engine lists for a definition: the display fields and the resolved schema
X_SCHEMA = {'properties': [{'name': 'model', 'path': 'model'}], 'params': [], 'capabilities': 0}


def _entry(definition):
    """The entry the stand-in engine lists for ``definition``: its title and protocol with the schema."""
    return {
        'title': definition.get('title'),
        'protocol': definition['protocol'],
        'icon': definition.get('icon'),
        **X_SCHEMA,
    }


def _seeded(provider='provider_x', sha='sha-x', version=3):
    """A seeded node's row as ``resolve_platform_nodes`` hands it: its definition is a file of the version's dist/."""
    return {
        'nodeId': f'rocketride.{provider}',
        'module': provider,
        'sha256': sha,
        'definition': 'services.json',
        'summary': {'title': 'X', 'iconSvg': X_SVG},
        'manifest': {},
        'version': version,
        'orgId': 'local',
        'artifactPath': f'orgs/local/files/.deployments/rocketride.{provider}/v{version}-abcd1234.json',
    }


def _uploaded(sha='sha-echo', version=2):
    """An uploaded node's row as ``resolve_nodes`` hands it: its definitions and icons are in the row."""
    return {
        'nodeId': 'acme.echo',
        'module': 'acme__echo',
        'sha256': sha,
        'services': {'services.json': dict(UPLOADED_DEFINITION)},
        'icons': {'echo.svg': '<svg id="echo"/>'},
        'version': version,
        'orgId': 'org-1',
        'artifactPath': f'orgs/org-1/files/.deployments/acme.echo/v{version}-abcd1234.json',
    }


class _Files:
    """The store's raw layer: the files a version's dist/ holds, and every path read."""

    def __init__(self, files):
        self.files = dict(files)
        self.read = []

    async def read_bytes(self, path):
        self.read.append(path)
        if path not in self.files:
            raise FileNotFoundError(path)
        return self.files[path]


@pytest.fixture
def store(monkeypatch):
    """A fresh process: no expansion kept, no declarations read, no request's nodes; the engine stands in."""
    from ai.account.store import Store

    calls = {'engine': [], 'warnings': []}
    monkeypatch.setattr(node_store, '_expanded', OrderedDict())
    monkeypatch.setattr(node_store, '_declarations', None)
    monkeypatch.setattr(node_store, '_declarations_unreadable', False)
    monkeypatch.setattr(node_store, 'warning', calls['warnings'].append)

    def engine(definition):
        calls['engine'].append(definition)
        return _entry(definition)

    monkeypatch.setattr(node_store, 'engine_entry', engine)
    # The engine has webhook itself (a server started --nodes=<folder>), nothing else
    monkeypatch.setattr(rocketlib, 'getServiceDefinition', lambda p: {'on': 'disk'} if p == 'webhook' else None)
    seeded_path = f'{_seeded()["artifactPath"][:-5]}/dist/services.json'
    files = _Files({seeded_path: b'// a definition may carry comments\n' + str(SEEDED_DEFINITION).encode()})

    class _FakeStore:
        _store = files

    monkeypatch.setattr(Store, 'instance', classmethod(lambda cls: _FakeStore()))
    calls['files'] = files
    # Each test reads the request's nodes in a context of its own
    token = node_store._resolved.set({})
    yield calls
    node_store._resolved.reset(token)


# ==== One node version ==================================================================


@pytest.mark.asyncio
async def test_a_seeded_nodes_definition_is_read_from_its_versions_dist_file(store):
    definition = await node_store.definition_of(_seeded())

    assert definition == SEEDED_DEFINITION
    assert store['files'].read == [f'{_seeded()["artifactPath"][:-5]}/dist/services.json']


@pytest.mark.asyncio
async def test_an_uploaded_nodes_definition_is_its_own_service_in_its_row_and_no_file_is_read(store):
    node = _uploaded()
    node['services']['services.other.json'] = {'protocol': 'other://'}

    assert await node_store.definition_of(node) == UPLOADED_DEFINITION
    assert store['files'].read == []


@pytest.mark.asyncio
async def test_a_row_that_names_no_definition_is_refused(store):
    with pytest.raises(ValueError, match='names no definition file'):
        await node_store.definition_of({**_seeded(), 'definition': ''})


@pytest.mark.asyncio
async def test_a_version_is_expanded_once_with_its_icon_inline_and_kept_by_its_digest(store):
    first = await node_store.expanded(_seeded())
    second = await node_store.expanded(_seeded())

    # One read, one engine call: the second answer is the one kept
    assert second is first
    assert len(store['engine']) == 1 and len(store['files'].read) == 1
    assert store['engine'][0] == {**SEEDED_DEFINITION, 'icon': X_ICON}
    assert first['definition']['icon'] == X_ICON
    assert first['schema'] == X_SCHEMA
    assert first['entry']['title'] == 'X'


@pytest.mark.asyncio
async def test_two_ids_of_one_folder_share_a_digest_and_are_expanded_apart(store):
    # A folder that defines several nodes gives each of its ids the folder's digest
    await node_store.expanded(_uploaded(sha='shared'))
    calendar = {**_uploaded(sha='shared'), 'nodeId': 'acme.calendar'}
    calendar['services'] = {'services.json': {**UPLOADED_DEFINITION, 'protocol': 'acme.calendar://'}}

    expanded = await node_store.expanded(calendar)

    assert expanded['definition']['protocol'] == 'acme.calendar://'
    assert len(store['engine']) == 2


@pytest.mark.asyncio
async def test_the_least_recently_used_expansion_goes_first_past_the_bound(store, monkeypatch):
    monkeypatch.setattr(node_store, 'EXPANDED_CACHE_SIZE', 2)
    a, b, c = (_uploaded(sha=sha) for sha in ('a', 'b', 'c'))

    await node_store.expanded(a)
    await node_store.expanded(b)
    await node_store.expanded(a)  # a is used again: b is now the least recent
    await node_store.expanded(c)

    assert list(node_store._expanded) == [('a', 'acme.echo'), ('c', 'acme.echo')]
    await node_store.expanded(b)
    assert len(store['engine']) == 4


@pytest.mark.asyncio
async def test_requests_that_need_one_version_at_once_share_one_read_and_one_expansion(store, monkeypatch):
    import asyncio

    reads = []
    real = node_store.definition_of

    async def definition_of(node):
        reads.append(node['sha256'])
        # Every waiter is asking before the first read answers
        await asyncio.sleep(0.05)
        return await real(node)

    monkeypatch.setattr(node_store, 'definition_of', definition_of)
    monkeypatch.setattr(node_store, '_expanding', {})

    results = await asyncio.gather(*(node_store.expanded(_uploaded(sha='once')) for _ in range(16)))

    assert reads == ['once'] and len(store['engine']) == 1
    assert all(result is results[0] for result in results)
    assert node_store._expanding == {}

    # A read that fails fails every request waiting on it, keeps nothing, and the next one reads again
    async def unreadable(node):
        reads.append(node['sha256'])
        await asyncio.sleep(0.05)
        raise OSError('the store did not answer')

    monkeypatch.setattr(node_store, 'definition_of', unreadable)
    failed = await asyncio.gather(
        *(node_store.expanded(_uploaded(sha='lost')) for _ in range(4)), return_exceptions=True
    )
    assert [type(error) for error in failed] == [OSError] * 4
    assert reads == ['once', 'lost'] and node_store._expanding == {}
    assert ('lost', 'acme.echo') not in node_store._expanded


@pytest.mark.asyncio
async def test_a_request_cancelled_while_a_version_expands_takes_no_other_requests_answer(store, monkeypatch):
    import asyncio

    reading = asyncio.Event()
    real = node_store.definition_of

    async def definition_of(node):
        await reading.wait()
        return await real(node)

    monkeypatch.setattr(node_store, 'definition_of', definition_of)
    monkeypatch.setattr(node_store, '_expanding', {})
    first = asyncio.ensure_future(node_store.expanded(_uploaded(sha='shared')))
    second = asyncio.ensure_future(node_store.expanded(_uploaded(sha='shared')))
    # Both wait on the one expansion; the request that began it goes away
    await asyncio.sleep(0)
    first.cancel()
    await asyncio.sleep(0)
    reading.set()

    gone, answer = await asyncio.gather(first, second, return_exceptions=True)

    assert isinstance(gone, asyncio.CancelledError)
    assert not isinstance(answer, BaseException) and answer['definition']['protocol'] == 'acme.echo://'
    # The expansion ended and was kept: the next request reads nothing
    assert await node_store.expanded(_uploaded(sha='shared')) is answer
    assert len(store['engine']) == 1 and node_store._expanding == {}


@pytest.mark.asyncio
async def test_a_definition_the_engine_refuses_raises_and_nothing_is_kept(store, monkeypatch):
    def refuse(definition):
        raise RuntimeError('InvalidParam: the definition is in the old node format')

    monkeypatch.setattr(node_store, 'engine_entry', refuse)

    with pytest.raises(RuntimeError, match='old node format'):
        await node_store.expanded(_uploaded())
    assert node_store._expanded == OrderedDict()


# ==== A request's nodes =================================================================


def _rail(monkeypatch, *, published=None, seeded=None, asked=None):
    """The rail answers ``published`` and ``seeded`` rows; ``asked`` records the providers each was asked for."""

    async def resolve_nodes(account_info, providers):
        providers = list(providers)
        if asked is not None:
            asked.setdefault('published', []).append(providers)
        out = {}
        for provider in providers:
            if provider not in (published or {}):
                raise PermissionError(f'Node {provider} is not published to you')
            out[provider] = dict(published[provider])
        return out

    async def resolve_platform_nodes(account_info, providers):
        providers = sorted(p for p in providers if '.' not in p)
        if asked is not None:
            asked.setdefault('seeded', []).append(providers)
        return {p: dict(seeded[p]) for p in providers if p in (seeded or {})}

    monkeypatch.setattr(node_deploy, 'resolve_nodes', resolve_nodes)
    monkeypatch.setattr(node_deploy, 'resolve_platform_nodes', resolve_platform_nodes)


PIPELINE = {
    'schema': 2,
    'components': [
        {'id': 'hook', 'provider': 'webhook'},
        {'id': 'x', 'provider': 'rocketride.provider_x'},
        {'id': 'echo', 'provider': 'Acme.Echo'},
    ],
}


@pytest.mark.asyncio
async def test_a_pipelines_seeded_and_published_nodes_are_resolved_and_the_engines_own_left_to_it(store, monkeypatch):
    asked = {}
    _rail(monkeypatch, published={'acme.echo': _uploaded()}, seeded={'provider_x': _seeded()}, asked=asked)

    nodes = await node_store.resolve(None, PIPELINE)

    assert sorted(nodes) == ['acme.echo', 'provider_x']
    assert nodes['provider_x']['definition']['icon'] == X_ICON and nodes['provider_x']['version'] == 3
    assert nodes['acme.echo']['schema'] == X_SCHEMA and nodes['acme.echo']['sha256'] == 'sha-echo'
    # The engine has webhook: its row is not even read
    assert asked == {'published': [['acme.echo']], 'seeded': [['provider_x']]}


@pytest.mark.asyncio
async def test_a_runs_resolution_keeps_the_engines_own_rows_unexpanded_for_the_run(store, monkeypatch):
    hook = {**_seeded('webhook', sha='sha-hook'), 'nodeId': 'rocketride.webhook'}
    _rail(monkeypatch, published={'acme.echo': _uploaded()}, seeded={'provider_x': _seeded(), 'webhook': hook})

    published, seeded = await node_store.resolve_kinds(None, PIPELINE)

    assert sorted(published) == ['acme.echo'] and sorted(seeded) == ['provider_x', 'webhook']
    assert 'entry' in seeded['provider_x'] and 'entry' not in seeded['webhook']
    assert seeded['webhook']['definition'] == 'services.json'


@pytest.mark.asyncio
async def test_a_published_node_no_rung_serves_refuses_a_run_and_is_left_out_of_a_description(store, monkeypatch):
    _rail(monkeypatch, published={}, seeded={'provider_x': _seeded()})

    with pytest.raises(PermissionError, match='acme.echo is not published to you'):
        await node_store.resolve(None, PIPELINE)
    assert sorted(await node_store.resolve(None, PIPELINE, strict=False)) == ['provider_x']


@pytest.mark.asyncio
async def test_a_published_named_node_the_engine_has_itself_runs_whether_or_not_a_rung_serves_it(store, monkeypatch):
    # A server started --nodes=<folder> whose folder holds acme.echo: the node sources' copy is the one that runs
    monkeypatch.setattr(rocketlib, 'getServiceDefinition', lambda p: {'on': 'disk'} if p == 'acme.echo' else None)
    _rail(monkeypatch, published={}, seeded={'provider_x': _seeded()})

    published, seeded = await node_store.resolve_kinds(None, PIPELINE)

    # No rung serves it: the run is not refused, and is handed no row of it
    assert published == {} and sorted(seeded) == ['provider_x']

    # A rung serves it: its row is kept for the run, unexpanded, as a seeded node's of the engine's own is
    _rail(monkeypatch, published={'acme.echo': _uploaded()}, seeded={})
    published, _ = await node_store.resolve_kinds(None, PIPELINE)
    assert published['acme.echo']['sha256'] == 'sha-echo' and 'entry' not in published['acme.echo']


@pytest.mark.asyncio
async def test_a_definition_the_engine_refuses_refuses_a_run_and_is_left_out_named_of_a_description(store, monkeypatch):
    _rail(monkeypatch, published={'acme.echo': _uploaded()}, seeded={'provider_x': _seeded()})

    def engine(definition):
        if definition['protocol'] == 'acme.echo://':
            raise RuntimeError('the credentials block of acme.echo is refused')
        return _entry(definition)

    monkeypatch.setattr(node_store, 'engine_entry', engine)

    with pytest.raises(RuntimeError, match='is refused'):
        await node_store.resolve(None, PIPELINE)
    assert sorted(await node_store.resolve(None, PIPELINE, strict=False)) == ['provider_x']
    assert store['warnings'] == [
        'NODE_REFUSED: acme.echo v2 is not served: the credentials block of acme.echo is refused'
    ]


@pytest.mark.asyncio
async def test_one_component_is_resolved_alone(store, monkeypatch):
    asked = {}
    _rail(monkeypatch, published={}, seeded={'provider_x': _seeded()}, asked=asked)

    nodes = await node_store.resolve(None, {'component': {'provider': 'Provider_X'}})

    assert sorted(nodes) == ['provider_x'] and asked['seeded'] == [['provider_x']]


@pytest.mark.asyncio
async def test_the_nodes_a_request_uses_are_its_lookups_and_no_other_requests(store, monkeypatch):
    _rail(monkeypatch, published={'acme.echo': _uploaded()}, seeded={'provider_x': _seeded()})
    nodes = await node_store.resolve(None, PIPELINE)

    node_store.use(nodes)

    # Each name in its one form, whatever its case
    assert node_store.served('rocketride.provider_x') == nodes['provider_x']['definition']
    assert node_store.schema('PROVIDER_X') == X_SCHEMA
    assert node_store.served('acme.echo')['protocol'] == 'acme.echo://'
    assert sorted(d['protocol'] for d in node_store.custom()) == ['acme.echo://', 'provider_x://']
    # The engine's own node is the engine's to answer
    assert node_store.served('webhook') is None and node_store.schema('webhook') is None
    # Another request (another context) sees none of them
    other = contextvars.Context().run(lambda: (node_store.custom(), node_store.served('provider_x')))
    assert other == ([], None)


@pytest.mark.asyncio
async def test_a_block_that_serves_other_nodes_gives_the_requests_own_back_after_it(store, monkeypatch):
    _rail(monkeypatch, published={'acme.echo': _uploaded()}, seeded={'provider_x': _seeded()})
    nodes = await node_store.resolve(None, PIPELINE)
    node_store.use({'provider_x': nodes['provider_x']})

    with node_store.using({'acme.echo': nodes['acme.echo']}):
        assert node_store.served('provider_x') is None and node_store.served('acme.echo') is not None

    assert node_store.served('provider_x') is not None and node_store.served('acme.echo') is None


def test_a_row_left_to_the_engine_serves_no_definition():
    # A resolved run keeps the engine's own node's row (no expansion): it is no custom service
    row = {**_seeded('webhook'), 'nodeId': 'rocketride.webhook'}

    assert node_store.published_definitions({'webhook': row}) == {}


def test_a_provider_is_read_where_a_component_names_it_and_nowhere_else():
    # No node inserts another: a provider nested in a config is not one the pipeline names
    components = [
        # old shape on purpose: a provider nested in a config, which must not be read as a provider
        {'provider': 'Webhook', 'config': {'llm': {'provider': 'provider_y'}}},
        {'provider': 'Provider_X'},
        {'provider': 'rocketride.llm_z'},
        'not a component',
    ]

    assert node_store._providers_of(components) == {'webhook', 'provider_x', 'llm_z'}


def test_node_config_falls_back_to_the_schema_of_a_node_the_request_resolved(store, monkeypatch):
    """One fallback serves every server-side resolution: the engine first, then the request's nodes."""
    from ai.common import node_config

    monkeypatch.setattr(node_config, 'getServiceSchema', lambda provider: None)
    node = {**_seeded(), 'definition': SEEDED_DEFINITION, 'entry': {}, 'schema': X_SCHEMA}
    with node_store.using({'provider_x': node}):
        assert node_config.node_schema('Provider_X') == X_SCHEMA
        assert node_config.node_schema('unknown') is None
    assert node_config.node_schema('provider_x') is None

    # A node the engine knows is the engine's, whatever the request holds
    own = {'properties': [], 'params': [], 'capabilities': 1}
    monkeypatch.setattr(node_config, 'getServiceSchema', lambda provider: own)
    with node_store.using({'provider_x': node}):
        assert node_config.node_schema('provider_x') == own


# ==== The credential declarations ======================================================

DECLARATION = {
    'protocol': 'provider_x://',
    'title': 'X',
    'properties': [],
    'credentials': {'type': 'xkey', 'label': 'X'},
}


def _public_rows(monkeypatch, rows, error=None):
    """The platform's public node rows, each carrying its version's node record; ``error`` fails the read."""
    asked = []

    async def publish_list(org_id, kind, audiences):
        asked.append((org_id, kind, audiences))
        if error is not None:
            raise error
        return rows

    monkeypatch.setattr(node_store.account, 'publish_list', publish_list)
    monkeypatch.setattr(node_store.account, 'platform_org_id', lambda: 'platform')
    return asked


def _row(node_id, declaration, *, org='platform', state='enabled', review='ready'):
    return {
        'projectId': node_id,
        'orgId': org,
        'state': state,
        'artifactState': review,
        'version': 1,
        'node': {'nodeId': node_id, 'declaration': declaration},
    }


@pytest.mark.asyncio
async def test_the_declarations_are_the_serving_public_platform_rows_ones_and_the_types_are_dropped(store, monkeypatch):
    from ai.egress import credential_types

    dropped = []
    monkeypatch.setattr(credential_types, 'forget_credential_types', lambda: dropped.append(True))
    other = {**DECLARATION, 'protocol': 'provider_y://'}
    asked = _public_rows(
        monkeypatch,
        [
            _row('rocketride.provider_x', DECLARATION),
            _row('rocketride.provider_x', other),  # a second row of one id: the first one counts
            _row('acme.thing', other, org='acme-org'),  # another org's public row
            _row('rocketride.disabled', other, state='disabled'),
            _row('rocketride.pending', other, review='submit'),
            _row('rocketride.plain', None),  # no credentials block declares a form
            _row('rocketride.webhook', {**other, 'protocol': 'webhook://'}),  # the engine has it itself
        ],
    )

    assert node_store.declarations() == (False, [])
    await node_store.refresh_declarations()

    assert node_store.declarations() == (True, [DECLARATION])
    assert node_store.unavailable() is None
    assert dropped == [True]
    assert asked == [('platform', 'node', [{'type': 'public', 'id': ''}])]


@pytest.mark.asyncio
async def test_declarations_that_cannot_be_read_are_unknown_and_the_caller_is_told_no_server_detail(store, monkeypatch):
    leaky = 'GET https://store.internal.example/bucket-7/orgs/local/files/.deployments failed reading C:/srv/rocketride'
    _public_rows(monkeypatch, [], error=OSError(leaky))

    await node_store.refresh_declarations()

    assert node_store.declarations() == (False, [])
    (logged,) = store['warnings']
    assert leaky in logged
    said = node_store.unavailable()
    assert said == node_store.DECLARATIONS_UNREADABLE and 'store.internal.example' not in said and 'C:/srv' not in said


@pytest.mark.asyncio
async def test_a_read_that_fails_on_a_running_server_keeps_the_declarations_read_before(store, monkeypatch):
    """Nothing reads the rail again until a public binding moves, so one failed read drops no node's type."""
    _public_rows(monkeypatch, [_row('rocketride.provider_x', DECLARATION)])
    await node_store.refresh_declarations()
    assert node_store.declarations() == (True, [DECLARATION])

    _public_rows(monkeypatch, [], error=OSError('the rail is away'))
    await node_store.refresh_declarations()

    # What was read stays known; the failed read is still reported
    assert node_store.declarations() == (True, [DECLARATION])
    assert node_store.unavailable() == node_store.DECLARATIONS_UNREADABLE

    # The next read that succeeds replaces them and clears the report
    _public_rows(monkeypatch, [])
    await node_store.refresh_declarations()
    assert node_store.declarations() == (True, []) and node_store.unavailable() is None


@pytest.mark.asyncio
async def test_a_read_of_the_declarations_that_ends_after_a_later_one_changes_nothing(store, monkeypatch):
    import asyncio

    answered = asyncio.Event()
    reads = []

    async def publish_list(org_id, kind, audiences):
        reads.append(kind)
        if len(reads) == 1:
            # The older read saw the node enabled, and answers only after the later one
            await answered.wait()
            return [_row('rocketride.provider_x', DECLARATION)]
        return [_row('rocketride.provider_x', DECLARATION, state='disabled')]

    monkeypatch.setattr(node_store.account, 'publish_list', publish_list)
    monkeypatch.setattr(node_store.account, 'platform_org_id', lambda: 'platform')

    older = asyncio.ensure_future(node_store.refresh_declarations())
    await asyncio.sleep(0)
    await node_store.refresh_declarations()
    assert len(reads) == 2 and node_store.declarations() == (True, [])

    answered.set()
    await older

    # The disabled node's type is not put back
    assert node_store.declarations() == (True, [])


@pytest.mark.asyncio
async def test_a_public_binding_moved_on_the_platforms_org_alone_reads_the_declarations_again(store, monkeypatch):
    asked = _public_rows(monkeypatch, [_row('rocketride.provider_x', DECLARATION)])

    await node_store.public_binding_changed('acme-org')
    assert asked == [] and node_store.declarations() == (False, [])

    await node_store.public_binding_changed('platform')
    assert len(asked) == 1 and node_store.declarations() == (True, [DECLARATION])
