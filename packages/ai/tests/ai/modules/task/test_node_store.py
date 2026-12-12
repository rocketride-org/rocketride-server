# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""EaaS keeps the nodes the server does not carry: their definitions for the engine's calls, their packages for a run."""

import base64
import json
import os

import pytest

from ai.constants import CONST_NODES_CONTRACT
from ai.modules.task import node_store

ON_DISK = {'protocol': 'webhook://', 'icon': 'webhook.svg'}
PACKAGED = {'protocol': 'provider_x://', 'icon': 'x.svg', 'maximum': 1.0}
X_ICON = 'data:image/svg+xml;base64,' + base64.b64encode(b'<svg id="x"/>').decode()


def _index(contract=CONST_NODES_CONTRACT):
    return {
        'contract': contract,
        'nodes': {
            'webhook': {
                'sha256': 'w',
                'services': {'services.json': json.dumps(ON_DISK)},
                'icons': {'webhook.svg': '<svg/>'},
            },
            'llm_x': {
                'sha256': 'x',
                'services': {'services.json': json.dumps(PACKAGED)},
                'icons': {'x.svg': '<svg id="x"/>'},
            },
        },
    }


@pytest.fixture
def server(tmp_path, monkeypatch):
    calls = {'parsed': [], 'unpacked': [], 'warnings': [], 'nodes': str(tmp_path)}
    monkeypatch.setattr(node_store, '_nodes', {})
    monkeypatch.setattr(node_store, '_providers', {})
    monkeypatch.setattr(node_store, '_definitions', {})
    monkeypatch.setattr(node_store, '_schemas', {})
    # start() marks the process as having read its index: restored after each test, so no other test sees it
    monkeypatch.setattr(node_store, '_started', False)
    # raising=False: absent on a store older than the reason it keeps, so only the tests of the reason fail there
    monkeypatch.setattr(node_store, '_unavailable', None, raising=False)
    monkeypatch.setattr(node_store, '_index', {})
    monkeypatch.setattr(node_store, '_on_disk', {})
    monkeypatch.setattr(node_store, 'getServiceDefinition', lambda p: {'on': 'disk'} if p == 'webhook' else None)
    # The second argument asks the engine for its internal services too (see the schema tests below)
    monkeypatch.setattr(node_store, 'getServiceDefinitions', lambda custom, internal: calls['parsed'].append(custom))
    monkeypatch.setattr(node_store, 'warning', calls['warnings'].append)
    monkeypatch.setattr(node_store.account, 'node_index', lambda: _index())
    monkeypatch.setattr(node_store.account, 'node_package', lambda name, sha256: f'{name}:{sha256}'.encode())
    monkeypatch.setattr(node_store.node_release, 'nodes_dir', lambda: str(tmp_path))
    monkeypatch.setattr(
        node_store.node_packages, 'unpack', lambda *args: calls['unpacked'].append(args) or f'{args[3]}/{args[0]}'
    )
    return calls


def test_only_the_nodes_not_on_disk_are_kept_with_their_icon_inline(server):
    node_store.start()

    expected = {**PACKAGED, 'icon': X_ICON}
    assert node_store.custom() == [expected]
    assert isinstance(node_store.custom()[0]['maximum'], float)
    # The engine parsed them once, at start
    assert server['parsed'] == [[expected]]
    assert server['warnings'] == []


def test_only_a_node_eaas_serves_has_a_served_definition(server):
    node_store.start()

    assert node_store.served('provider_x') == {**PACKAGED, 'icon': X_ICON}
    assert node_store.served('webhook') is None and node_store.served('filesys') is None


def test_an_icon_the_index_does_not_hold_is_dropped(server, monkeypatch):
    index = _index()
    index['nodes']['llm_x']['icons'] = {}
    monkeypatch.setattr(node_store.account, 'node_index', lambda: index)

    node_store.start()

    assert node_store.custom() == [{'protocol': 'provider_x://', 'maximum': 1.0}]


def _break_index(server, monkeypatch, broken):
    """Make the index the store reads unusable in the way ``broken`` names."""
    if broken == 'contract':
        monkeypatch.setattr(node_store.account, 'node_index', lambda: _index(CONST_NODES_CONTRACT + 1))
    elif broken == 'unavailable':

        def unavailable():
            raise OSError('offline')

        monkeypatch.setattr(node_store.account, 'node_index', unavailable)
    elif broken == 'malformed':
        index = _index()
        del index['nodes']['llm_x']['services']
        monkeypatch.setattr(node_store.account, 'node_index', lambda: index)
    elif broken == 'no-sha256':
        # Next to a copy an earlier release unpacked, the entry is read when it is replaced
        index = _index()
        del index['nodes']['webhook']['sha256']
        monkeypatch.setattr(node_store.account, 'node_index', lambda: index)
        _unpacked_before(server, 'webhook', 'older')
    else:

        def refuse(definitions, internal):
            raise RuntimeError('The icon of provider_x must be inline (a data: URL)')

        monkeypatch.setattr(node_store, 'getServiceDefinitions', refuse)


@pytest.mark.parametrize('broken', ['contract', 'unavailable', 'malformed', 'refused', 'no-sha256'])
def test_an_index_it_cannot_use_serves_nothing(server, monkeypatch, broken):
    _break_index(server, monkeypatch, broken)
    node_store.start()

    assert (
        node_store.custom() == [] and node_store.place({'schema': 2, 'components': [{'provider': 'provider_x'}]}) == []
    )
    assert len(server['warnings']) == 1


@pytest.mark.parametrize('broken', ['contract', 'unavailable', 'malformed', 'no-sha256'])
def test_an_isolated_run_is_refused_with_the_index_error_while_the_index_cannot_be_read(server, monkeypatch, broken):
    # Without the index nothing says which of the engine's nodes a task's image lacks (#3508); a child process
    # still loads them from disk at its start-up scan
    _break_index(server, monkeypatch, broken)
    node_store.start()
    pipeline = {'schema': 2, 'components': [{'provider': 'webhook'}]}

    with pytest.raises(RuntimeError) as refused:
        node_store.place(pipeline, isolated=True)

    # The caller's fixed sentence, never the logged text
    assert str(refused.value) == node_store.unavailable()
    assert str(refused.value) in (node_store.VERSION_MISMATCH, node_store.INDEX_UNREADABLE)
    assert node_store.place(pipeline) == []
    assert server['unpacked'] == []


@pytest.mark.asyncio
async def test_a_services_catalogue_built_before_the_store_read_its_index_is_dropped_by_start(server, monkeypatch):
    # An installed server's Python nodes are its served nodes: a catalogue built before the store has
    # read its index (a schedule due during start-up) lists the C++ nodes alone, so start() drops it
    from ai.modules.task import services_catalog

    built = []

    def definitions(custom):
        built.append(custom)
        return {'services': {}, 'version': 1}

    services_catalog.invalidate()
    monkeypatch.setattr(services_catalog, 'getServiceDefinitions', definitions)
    try:
        await services_catalog.get_summary()
        await services_catalog.get_summary()
        assert built == [[]]

        node_store.start()

        await services_catalog.get_summary()
        assert len(built) == 2 and built[-1] == node_store.custom() != []
    finally:
        services_catalog.invalidate()


@pytest.mark.parametrize('broken', ['contract', 'unavailable', 'unwritable'])
def test_an_index_the_store_cannot_use_is_final_until_a_restart_and_both_caches_are_dropped_anyway(
    server, monkeypatch, broken
):
    # start() runs once per process: what an unusable index leaves (only the nodes the server carries) stands
    # until the server is restarted, and nothing built before the store read its index is kept on that path either
    from ai.egress import credential_types
    from ai.modules.task import services_catalog

    dropped = []
    monkeypatch.setattr(credential_types, 'forget_credential_types', lambda: dropped.append('types'))
    monkeypatch.setattr(services_catalog, 'invalidate', lambda: dropped.append('catalogue'))
    if broken == 'contract':
        monkeypatch.setattr(node_store.account, 'node_index', lambda: _index(CONST_NODES_CONTRACT + 1))
    elif broken == 'unavailable':

        def unavailable():
            raise OSError('offline')

        monkeypatch.setattr(node_store.account, 'node_index', unavailable)
    else:
        monkeypatch.setattr(node_store, '_unwritable', lambda nodes_dir: f'{nodes_dir} is not writable')

    node_store.start()

    assert node_store.started() and node_store.custom() == [] and sorted(dropped) == ['catalogue', 'types']
    (said,) = server['warnings']
    prefix = 'NODE_VERSION_MISMATCH: ' if broken == 'contract' else 'NODE_REGISTRY_UNAVAILABLE: '
    assert said.startswith(prefix) and 'until the server is restarted' in said
    # A caller is told the case's fixed sentence, never the logged text
    assert (
        node_store.unavailable()
        == {
            'contract': node_store.VERSION_MISMATCH,
            'unavailable': node_store.INDEX_UNREADABLE,
            'unwritable': node_store.NODES_READ_ONLY,
        }[broken]
    )


@pytest.mark.parametrize('index', ['usable', 'unusable'])
def test_the_store_says_it_has_read_its_index_once_start_has_run_whatever_the_index(server, monkeypatch, index):
    # Until then, nothing built from the engine's answer for this process's served nodes may be kept
    monkeypatch.setattr(node_store, '_started', False)
    if index == 'unusable':
        monkeypatch.setattr(node_store.account, 'node_index', lambda: _index(CONST_NODES_CONTRACT + 1))
    assert node_store.started() is False

    node_store.start()

    assert node_store.started() is True
    # Only an index the store cannot use leaves a reason; a usable one leaves none
    assert (node_store.unavailable() is None) == (index == 'usable')


def test_a_node_the_engine_refuses_is_left_out_named_and_the_others_are_served(server, monkeypatch):
    # A second served node, whose connection form the engine refuses (it differs from the server's own)
    index = _index()
    bad = {'protocol': 'provider_y://', 'icon': 'y.svg'}
    index['nodes']['llm_y'] = {
        'sha256': 'y',
        'services': {'services.json': json.dumps(bad)},
        'icons': {'y.svg': '<svg/>'},
    }
    monkeypatch.setattr(node_store.account, 'node_index', lambda: index)
    sentence = 'The credential type openai defines the field "apikey" one way in nodes/llm_openai and another in llm_y'

    def engine(custom, internal):
        server['parsed'].append([definition['protocol'] for definition in custom])
        if any(definition['protocol'] == 'provider_y://' for definition in custom):
            raise RuntimeError(sentence)

    monkeypatch.setattr(node_store, 'getServiceDefinitions', engine)

    node_store.start()

    # llm_x is served; llm_y is not, and the warning names it with the engine's sentence
    assert node_store.custom() == [{**PACKAGED, 'icon': X_ICON}]
    assert node_store.served('provider_x') is not None and node_store.served('provider_y') is None
    assert server['warnings'] == [f'NODE_REFUSED: llm_y is not served: {sentence}']
    # Together first; then the set built a node at a time in name order (llm_x, then llm_x with llm_y);
    # llm_y is asked again against the grown set, and once a pass takes none it is dropped
    assert server['parsed'] == [
        ['provider_x://', 'provider_y://'],
        ['provider_x://'],
        ['provider_x://', 'provider_y://'],
        ['provider_x://', 'provider_y://'],
    ]


def test_a_run_gets_on_disk_only_the_nodes_its_pipeline_names_that_the_server_lacks(server):
    node_store.start()

    placed = node_store.place({'schema': 2, 'components': [{'provider': 'webhook'}, {'provider': 'provider_x'}]})

    assert placed == ['llm_x']
    assert server['unpacked'] == [('llm_x', b'llm_x:x', 'x', server['nodes'])]


def test_a_node_already_unpacked_is_placed_without_reading_its_package(server, monkeypatch):
    os.makedirs(os.path.join(server['nodes'], 'llm_x'))
    with open(os.path.join(server['nodes'], 'llm_x', node_store.node_packages.DIGEST_FILE), 'w') as file:
        file.write('x')

    def offline(name, sha256):
        raise OSError('the node archive is not read')

    monkeypatch.setattr(node_store.account, 'node_package', offline)
    node_store.start()

    assert node_store.place({'schema': 2, 'components': [{'provider': 'provider_x'}]}) == ['llm_x']
    assert server['unpacked'] == []


def test_a_served_node_is_found_whatever_the_case_of_its_name(server):
    node_store.start()

    assert node_store.served('Provider_X') == {**PACKAGED, 'icon': X_ICON}
    assert node_store.place({'schema': 2, 'components': [{'provider': 'Provider_X'}]}) == ['llm_x']
    # A provider is read where a component names it, nowhere else: no node inserts another
    assert (
        node_store.place(
            # old shape on purpose: a provider nested in a config, which placement must not read
            {'schema': 2, 'components': [{'provider': 'webhook', 'config': {'llm': {'provider': 'provider_x'}}}]}
        )
        == []
    )


def test_a_served_node_the_index_names_in_capitals_is_found_in_lower_case(server, monkeypatch):
    index = _index()
    index['nodes']['llm_x']['services'] = {'services.json': json.dumps({**PACKAGED, 'protocol': 'Provider_X://'})}
    monkeypatch.setattr(node_store.account, 'node_index', lambda: index)

    node_store.start()

    assert node_store.served('provider_x') is not None
    assert node_store.place({'schema': 2, 'components': [{'provider': 'provider_x'}]}) == ['llm_x']


def test_a_served_node_comes_with_the_served_nodes_it_imports(server, monkeypatch):
    index = _index()
    index['nodes']['llm_x']['requires'] = ['embed_y']
    for name, requires in (('embed_y', ['embed_z']), ('embed_z', ['webhook'])):
        protocol = f'{name}_p://'
        index['nodes'][name] = {
            'sha256': name,
            'services': {'services.json': json.dumps({'protocol': protocol})},
            'icons': {},
            'requires': requires,
        }
    monkeypatch.setattr(node_store.account, 'node_index', lambda: index)
    node_store.start()

    # Each after the nodes it imports
    assert node_store.place({'schema': 2, 'components': [{'provider': 'provider_x'}]}) == [
        'embed_z',
        'embed_y',
        'llm_x',
    ]
    assert [args[0] for args in server['unpacked']] == ['embed_z', 'embed_y', 'llm_x']


def test_a_node_whose_import_fails_to_unpack_is_not_unpacked(server, monkeypatch):
    # Named to sort after llm_x, so path order alone would unpack llm_x first
    index = _index()
    index['nodes']['llm_x']['requires'] = ['zeta_y']
    index['nodes']['zeta_y'] = {
        'sha256': 'z',
        'services': {'services.json': json.dumps({'protocol': 'zeta_y_p://'})},
        'icons': {},
    }
    monkeypatch.setattr(node_store.account, 'node_index', lambda: index)
    node_store.start()

    def unpack(*args):
        server['unpacked'].append(args)
        if args[0] == 'zeta_y':
            raise OSError('disk full')

    monkeypatch.setattr(node_store.node_packages, 'unpack', unpack)

    with pytest.raises(OSError):
        node_store.place({'schema': 2, 'components': [{'provider': 'provider_x'}]})
    assert [args[0] for args in server['unpacked']] == ['zeta_y']


def test_a_served_library_with_no_service_is_placed_with_the_node_that_imports_it(server, monkeypatch):
    index = _index()
    index['nodes']['llm_x']['requires'] = ['helper_x']
    index['nodes']['helper_x'] = {'sha256': 'h', 'services': {}, 'icons': {}}
    monkeypatch.setattr(node_store.account, 'node_index', lambda: index)
    node_store.start()

    assert node_store.place({'schema': 2, 'components': [{'provider': 'provider_x'}]}) == ['helper_x', 'llm_x']
    assert [args[0] for args in server['unpacked']] == ['helper_x', 'llm_x']


def test_a_pipeline_that_names_no_served_node_unpacks_nothing(server):
    node_store.start()

    assert node_store.place({'schema': 2, 'components': [{'provider': 'webhook'}, {'provider': 'filesys'}]}) == []
    assert server['unpacked'] == []


def test_a_package_that_cannot_be_read_fails_the_launch(server, monkeypatch):
    node_store.start()

    def offline(name, sha256):
        raise FileNotFoundError('llm_x.rrnode is not in releases server-v1')

    monkeypatch.setattr(node_store.account, 'node_package', offline)

    with pytest.raises(FileNotFoundError):
        node_store.place({'schema': 2, 'components': [{'provider': 'provider_x'}]})


def test_a_provider_two_nodes_claim_is_served_by_the_first_and_warned_about(server, monkeypatch):
    index = _index()
    index['nodes']['llm_y'] = {**index['nodes']['llm_x'], 'sha256': 'y'}
    monkeypatch.setattr(node_store.account, 'node_index', lambda: index)

    node_store.start()

    assert node_store._providers['provider_x'] == 'llm_x'
    assert node_store.custom() == [{**PACKAGED, 'icon': X_ICON}]
    assert len(server['warnings']) == 1 and 'provider_x' in server['warnings'][0]


def test_a_read_only_install_serves_nothing_and_says_so_once(server, monkeypatch):
    def read_only(dir=None, **kwargs):
        # What a read-only mount answers; a chmod cannot make a folder read-only on Windows
        raise OSError(30, 'Read-only file system', dir)

    monkeypatch.setattr(node_store.tempfile, 'NamedTemporaryFile', read_only)

    node_store.start()

    assert (
        node_store.custom() == [] and node_store.place({'schema': 2, 'components': [{'provider': 'provider_x'}]}) == []
    )
    assert len(server['warnings']) == 1
    assert 'not writable' in server['warnings'][0] and 'llm_x' in server['warnings'][0]
    assert node_store.unavailable() == node_store.NODES_READ_ONLY


def test_what_a_caller_is_told_holds_no_server_detail_the_log_keeps(server, monkeypatch):
    # The exception's text can name a store URL, a path or a bucket: the log keeps it, the caller's sentence does not
    leaky = 'GET https://store.internal.example/bucket-7/nodes/index.json failed reading C:/srv/rocketride/nodes'

    def unreadable():
        raise OSError(leaky)

    monkeypatch.setattr(node_store.account, 'node_index', unreadable)
    node_store.start()

    (logged,) = server['warnings']
    assert leaky in logged
    said = node_store.unavailable()
    assert said == node_store.INDEX_UNREADABLE and 'store.internal.example' not in said and 'C:/srv' not in said


def test_a_read_only_install_still_names_the_copies_on_disk(server, monkeypatch):
    """Nothing more can be unpacked, but the copies an earlier run left load in every run."""
    _unpacked_before(server, 'webhook', 'w')

    def read_only(dir=None, **kwargs):
        raise OSError(30, 'Read-only file system', dir)

    monkeypatch.setattr(node_store.tempfile, 'NamedTemporaryFile', read_only)
    node_store.start()

    pipeline = {'schema': 2, 'components': [{'provider': 'webhook'}, {'provider': 'provider_x'}]}
    assert node_store.place(pipeline) == ['webhook']
    # The index was read: a task in a container or a pod gets the copies too
    assert node_store.place(pipeline, isolated=True) == ['webhook']


def _unpacked_before(server, name, digest):
    """A folder an earlier EaaS unpacked into nodes/, with the digest of the package it came from."""
    os.makedirs(os.path.join(server['nodes'], name))
    with open(os.path.join(server['nodes'], name, node_store.node_packages.DIGEST_FILE), 'w') as file:
        file.write(digest)


def test_a_pipeline_naming_a_node_whose_folder_is_another_releases_gets_this_releases_copy(server):
    # place() replaces a folder whose digest is not this release's (behaviour older than the engine rule
    # that does not load such a folder; that rule is the engine's own test). Pinned here because the
    # rule relies on it: a served node whose stale folder the engine left out gets this release's code
    node_store.start()
    _unpacked_before(server, 'llm_x', 'older')

    placed = node_store.place({'schema': 2, 'components': [{'provider': 'provider_x'}]})

    assert placed == ['llm_x']
    assert server['unpacked'] == [('llm_x', b'llm_x:x', 'x', server['nodes'])]


def _refusing(server, monkeypatch, bad: str) -> None:
    """The engine refuses every call naming ``bad``'s protocol, and takes every other."""

    def engine(custom, internal):
        server['parsed'].append([definition['protocol'] for definition in custom])
        if any(definition['protocol'] == bad for definition in custom):
            raise RuntimeError(f'{bad} is refused')

    monkeypatch.setattr(node_store, 'getServiceDefinitions', engine)


def test_a_refused_nodes_package_never_replaces_its_copy_on_disk(server, monkeypatch):
    # An earlier release's copy of llm_x is on disk; this release's llm_x is refused: written over the old
    # copy, it would be the folder the next start loads as this release's
    _unpacked_before(server, 'llm_x', 'older')
    _refusing(server, monkeypatch, 'provider_x://')

    node_store.start()

    assert node_store.served('provider_x') is None and server['unpacked'] == []
    assert any(said.startswith('NODE_REFUSED: llm_x ') for said in server['warnings'])


def test_a_node_importing_a_refused_node_is_left_out_naming_it(server, monkeypatch):
    index = _index()
    index['nodes']['llm_x']['requires'] = ['tool_z']
    index['nodes']['tool_z'] = {
        'sha256': 'z',
        'services': {'services.json': json.dumps({'protocol': 'provider_z://'})},
        'icons': {},
    }
    index['nodes']['llm_w'] = {
        'sha256': 'w2',
        'services': {'services.json': json.dumps({'protocol': 'provider_w://'})},
        'icons': {},
        'requires': ['llm_x'],
    }
    monkeypatch.setattr(node_store.account, 'node_index', lambda: index)
    _refusing(server, monkeypatch, 'provider_z://')

    node_store.start()

    # tool_z is refused; llm_x imports it, and llm_w imports llm_x: both left out, each naming why
    assert [node_store.served(p) is None for p in ('provider_z', 'provider_x', 'provider_w')] == [True, True, True]
    assert 'NODE_REFUSED: llm_x is not served: it imports tool_z, which is not served' in server['warnings']
    assert 'NODE_REFUSED: llm_w is not served: it imports llm_x, which is not served' in server['warnings']


def test_the_set_left_after_importers_are_dropped_is_asked_again_until_the_engine_takes_it(server, monkeypatch):
    # tool_z is refused; llm_x imports it and is left out; embed_e is taken only beside llm_x, so the set
    # left without llm_x is one the engine refuses: it is asked again, and embed_e is left out with its sentence
    index = _index()
    index['nodes']['llm_x']['requires'] = ['tool_z']
    for name, protocol in (('tool_z', 'provider_z'), ('embed_e', 'provider_e')):
        index['nodes'][name] = {
            'sha256': name,
            'services': {'services.json': json.dumps({'protocol': f'{protocol}://'})},
            'icons': {},
        }
    monkeypatch.setattr(node_store.account, 'node_index', lambda: index)

    def engine(custom, internal):
        protocols = [definition['protocol'] for definition in custom]
        server['parsed'].append(protocols)
        if 'provider_z://' in protocols:
            raise RuntimeError('provider_z is refused')
        if 'provider_e://' in protocols and 'provider_x://' not in protocols:
            raise RuntimeError('provider_e needs provider_x')

    monkeypatch.setattr(node_store, 'getServiceDefinitions', engine)

    node_store.start()

    assert node_store.custom() == []
    assert 'NODE_REFUSED: llm_x is not served: it imports tool_z, which is not served' in server['warnings']
    assert 'NODE_REFUSED: embed_e is not served: provider_e needs provider_x' in server['warnings']


def test_a_copy_an_earlier_release_unpacked_is_replaced_at_start(server):
    # webhook's folder on disk holds an earlier release's copy, which the engine does not load: not this index's
    _unpacked_before(server, 'webhook', 'older')

    node_store.start()

    assert server['unpacked'] == [('webhook', b'webhook:w', 'w', server['nodes'])]
    assert len(server['warnings']) == 1 and 'webhook' in server['warnings'][0] and 'replaced' in server['warnings'][0]


def test_a_copy_replaced_at_start_comes_with_the_nodes_it_now_imports(server, monkeypatch):
    # Release N unpacked llm_x, so the scan registered it; this release's llm_x imports embed_y, not on disk
    index = _index()
    index['nodes']['llm_x']['requires'] = ['embed_y', 'webhook']
    index['nodes']['embed_y'] = {'sha256': 'e', 'services': {}, 'icons': {}}
    monkeypatch.setattr(node_store.account, 'node_index', lambda: index)
    monkeypatch.setattr(
        node_store, 'getServiceDefinition', lambda p: {'on': 'disk'} if p in ('webhook', 'provider_x') else None
    )
    _unpacked_before(server, 'llm_x', 'older')
    # The server's own folder, which it imports too, stays as it is
    os.makedirs(os.path.join(server['nodes'], 'webhook'))

    node_store.start()

    # What it imports first; a pipeline naming llm_x places nothing, as the engine has it, but names
    # the copy its run loads (webhook is the server's own; this fake unpack leaves no embed_y folder)
    assert [args[0] for args in server['unpacked']] == ['embed_y', 'llm_x']
    assert node_store.place({'schema': 2, 'components': [{'provider': 'provider_x'}]}) == ['llm_x']
    assert [args[0] for args in server['unpacked']] == ['embed_y', 'llm_x']


def test_a_copy_with_this_releases_digest_is_left_alone(server):
    _unpacked_before(server, 'webhook', 'w')

    node_store.start()

    assert server['unpacked'] == [] and server['warnings'] == []


def test_a_node_folder_the_server_carries_is_left_alone(server):
    os.makedirs(os.path.join(server['nodes'], 'webhook'))

    node_store.start()

    assert server['unpacked'] == [] and server['warnings'] == []


def test_a_copy_an_earlier_run_unpacked_is_named_after_the_nodes_placed(server):
    # After a restart the scan loaded webhook from the copy an earlier run unpacked, so EaaS no longer
    # serves it; a run in a container of its own still needs that folder
    _unpacked_before(server, 'webhook', 'w')
    node_store.start()

    placed = node_store.place({'schema': 2, 'components': [{'provider': 'webhook'}, {'provider': 'provider_x'}]})

    assert placed == ['llm_x', 'webhook']
    assert server['unpacked'] == [('llm_x', b'llm_x:x', 'x', server['nodes'])]


def test_a_node_folder_the_server_carries_is_not_named(server):
    os.makedirs(os.path.join(server['nodes'], 'webhook'))
    node_store.start()

    assert node_store.place({'schema': 2, 'components': [{'provider': 'webhook'}, {'provider': 'provider_x'}]}) == [
        'llm_x'
    ]


def test_a_placed_node_comes_with_the_copy_an_earlier_run_unpacked_of_what_it_imports(server, monkeypatch):
    index = _index()
    index['nodes']['llm_x']['requires'] = ['webhook']
    monkeypatch.setattr(node_store.account, 'node_index', lambda: index)
    _unpacked_before(server, 'webhook', 'w')
    node_store.start()

    assert node_store.place({'schema': 2, 'components': [{'provider': 'provider_x'}]}) == ['llm_x', 'webhook']
    assert [args[0] for args in server['unpacked']] == ['llm_x']


def test_an_earlier_copy_that_cannot_be_replaced_names_its_folder(server, monkeypatch):
    _unpacked_before(server, 'webhook', 'older')

    def refused(*args):
        raise OSError('read-only')

    monkeypatch.setattr(node_store.node_packages, 'unpack', refused)

    node_store.start()

    assert len(server['warnings']) == 1
    assert os.path.join(server['nodes'], 'webhook') in server['warnings'][0] and 'delete it' in server['warnings'][0]
    # The nodes it serves are still served
    assert node_store.served('provider_x') is not None


def test_a_copy_an_earlier_release_unpacked_that_this_release_does_not_list_is_named(server):
    _unpacked_before(server, 'llm_gone', 'older')
    # The server's own folder, which no index lists, is not EaaS's to name
    os.makedirs(os.path.join(server['nodes'], 'filesys'))

    node_store.start()

    assert len(server['warnings']) == 1
    assert os.path.join(server['nodes'], 'llm_gone') in server['warnings'][0] and 'delete it' in server['warnings'][0]
    assert server['unpacked'] == [] and node_store.served('provider_x') is not None


def test_an_install_writable_only_in_nodes_serves_its_nodes(server, monkeypatch):
    named = node_store.tempfile.NamedTemporaryFile

    def only_in_nodes(dir=None, **kwargs):
        if dir != server['nodes']:
            raise OSError(30, 'Read-only file system', dir)
        return named(dir=dir, **kwargs)

    monkeypatch.setattr(node_store.tempfile, 'NamedTemporaryFile', only_in_nodes)

    node_store.start()

    assert server['warnings'] == [] and node_store.served('provider_x') is not None


# The engine's listing for the served node: what it resolved from the definition, with the rest it lists
X_SCHEMA = {'properties': [{'name': 'model', 'path': 'model'}], 'params': [], 'capabilities': 0}


def test_the_schema_the_engine_resolved_for_a_served_node_is_kept(server, monkeypatch):
    """A server-side lookup needs the resolved schema before the node is unpacked; the engine made it at start."""
    listed = {'version': 1, 'services': {'Provider_X': {**X_SCHEMA, 'title': 'X', 'protocol': 'provider_x://'}}}
    monkeypatch.setattr(node_store, 'getServiceDefinitions', lambda custom, internal: listed)

    node_store.start()

    assert node_store.schema('provider_x') == X_SCHEMA, 'only what resolveConfig consumes'
    assert node_store.schema('PROVIDER_X') == X_SCHEMA
    assert node_store.schema('webhook') is None, "a node the server carries is the engine's to answer"


def test_the_engine_is_asked_for_the_internal_services_too(server, monkeypatch):
    """A pipeline names an internal node like any other, and the listing a UI gets leaves it out."""
    asked = []

    def listing(custom, internal):
        asked.append(internal)
        # What the engine lists: the internal service only when asked for it
        return {'version': 1, 'services': {'provider_x': X_SCHEMA} if internal else {}}

    monkeypatch.setattr(node_store, 'getServiceDefinitions', listing)

    node_store.start()

    assert asked == [True]
    assert node_store.schema('provider_x') == X_SCHEMA


def test_node_config_falls_back_to_the_schema_of_a_served_node(server, monkeypatch):
    """One fallback serves every server-side resolution: the engine first, then the node store."""
    from ai.common import node_config

    monkeypatch.setattr(node_store, '_schemas', {'provider_x': X_SCHEMA})
    monkeypatch.setattr(node_config, 'getServiceSchema', lambda provider: None)
    assert node_config.node_schema('Provider_X') == X_SCHEMA
    assert node_config.node_schema('unknown') is None

    # A node the engine knows is the engine's, whatever the store holds
    own = {'properties': [], 'params': [], 'capabilities': 1}
    monkeypatch.setattr(node_config, 'getServiceSchema', lambda provider: own)
    assert node_config.node_schema('provider_x') == own


def test_a_node_the_engine_refuses_keeps_no_schema(server, monkeypatch):
    def refuse(custom, internal):
        raise RuntimeError('InvalidParam: the definition is in the old node format')

    monkeypatch.setattr(node_store, 'getServiceDefinitions', refuse)

    node_store.start()

    # The one served node is refused alone and named; nothing is served and no schema is kept
    assert node_store.custom() == [] and node_store.schema('provider_x') is None
    assert server['warnings'] == [
        'NODE_REFUSED: llm_x is not served: InvalidParam: the definition is in the old node format'
    ]


def test_a_served_node_whose_credentials_block_breaks_a_rule_is_warned_about_once_at_start(server, monkeypatch):
    """A block the engine took (it checks the shape) but whose when names no setting of the node: said at start."""
    from ai.modules.task import task_credentials

    from ...egress.types_fixture import fixture_schemas, fixture_types

    # The credential types from the fixture, not the live egress catalogue: with no catalogue the check
    # skips the block (no warning), and one without openai would warn of the type instead of the when
    schemas, table = fixture_schemas(), fixture_types()
    assert 'openai' in table
    monkeypatch.setattr(task_credentials, 'credential_types', lambda: table)
    monkeypatch.setattr(task_credentials, 'load_credential_types', lambda: schemas)
    # A served node declares the form of its type (a label is enough here: the engine is mocked)
    service = {**PACKAGED, 'credentials': {'type': 'openai', 'label': 'OpenAI', 'when': {'nope': ['x']}}}
    index = _index()
    index['nodes']['llm_x']['services'] = {'services.json': json.dumps(service)}
    monkeypatch.setattr(node_store.account, 'node_index', lambda: index)
    listed = {'version': 1, 'services': {'provider_x': X_SCHEMA}}
    monkeypatch.setattr(node_store, 'getServiceDefinitions', lambda custom, internal: listed)

    node_store.start()

    # The node is still served: the engine took it, and a run that uses it is refused there
    assert node_store.schema('provider_x') == X_SCHEMA
    (said,) = server['warnings']
    assert said.startswith('NODE_CREDENTIALS_INVALID: ') and 'provider_x' in said and '"nope"' in said


def test_an_isolated_run_gets_the_nodes_a_source_tree_engine_loads(server, monkeypatch):
    # A development engine loads webhook from nodes/src/nodes, so nodes/ has no folder of it; a task in
    # a container or a pod sees only nodes/
    def unpack(name, data, sha256, nodes_dir):
        server['unpacked'].append(name)
        _unpacked_before(server, name, sha256)

    monkeypatch.setattr(node_store.node_packages, 'unpack', unpack)
    node_store.start()
    pipeline = {'schema': 2, 'components': [{'provider': 'webhook'}, {'provider': 'provider_x'}]}

    assert node_store.place(pipeline) == ['llm_x']
    assert node_store.place(pipeline, isolated=True) == ['llm_x', 'webhook']
    assert server['unpacked'] == ['llm_x', 'webhook']


def test_an_isolated_run_leaves_the_server_s_own_folder_alone(server):
    os.makedirs(os.path.join(server['nodes'], 'webhook'))
    node_store.start()

    assert node_store.place({'schema': 2, 'components': [{'provider': 'webhook'}]}, isolated=True) == []
    assert server['unpacked'] == []


@pytest.mark.parametrize('why', ['engine', 'reference-only', 'imports-refused', 'older-copy'])
def test_an_isolated_run_gets_no_node_the_start_refused_that_a_copy_on_disk_imports(server, monkeypatch, why):
    # webhook is on disk (a source tree's: nodes/ has no folder of it) and this index's webhook imports tool_z,
    # which the start refuses. A run never places tool_z, so a task in a container or a pod gets no copy of it
    # either, and its package is never written into nodes/, where every engine started later would load it
    index = _index()
    index['nodes']['webhook']['requires'] = ['tool_z']
    service = {'protocol': 'provider_z://'}
    if why == 'reference-only':
        service['credentials'] = {'type': 'z_type'}
    index['nodes']['tool_z'] = {'sha256': 'z', 'services': {'services.json': json.dumps(service)}, 'icons': {}}
    if why == 'imports-refused':
        index['nodes']['tool_z']['requires'] = ['tool_q']
        index['nodes']['tool_q'] = {
            'sha256': 'q',
            'services': {'services.json': json.dumps({'protocol': 'provider_q://'})},
            'icons': {},
        }
        _refusing(server, monkeypatch, 'provider_q://')
    elif why != 'reference-only':
        _refusing(server, monkeypatch, 'provider_z://')
    if why == 'older-copy':
        # The engine does not load an earlier release's folder, and the start does not replace a refused node's
        _unpacked_before(server, 'tool_z', 'older')
    monkeypatch.setattr(node_store.account, 'node_index', lambda: index)

    def unpack(name, data, sha256, nodes_dir):
        server['unpacked'].append(name)
        _unpacked_before(server, name, sha256)

    monkeypatch.setattr(node_store.node_packages, 'unpack', unpack)
    node_store.start()
    pipeline = {'schema': 2, 'components': [{'provider': 'webhook'}]}

    assert node_store.served('provider_z') is None
    assert node_store.place(pipeline) == []
    assert node_store.place(pipeline, isolated=True) == ['webhook']
    assert server['unpacked'] == ['webhook']


# ==== An installed server, through the real engine =====================================


def _served_node(name: str, kind: str = 'servedonly', declares: bool = True, key: object = None) -> dict:
    """A served node of a type no node the engine carries declares: it declares the form, or only references it."""
    definition = key if key is not None else {'type': 'string', 'title': 'Key', 'secret': True}
    credentials = {'type': kind}
    if declares:
        credentials.update({'label': 'Served only', 'properties': [f'{name}.apikey']})
    return {
        'title': 'Served Only',
        'protocol': f'{name}://',
        'path': f'nodes.{name}',
        'prefix': name,
        'register': 'filter',
        'node': 'python',
        'classType': ['text'],
        'capabilities': [],
        'lanes': {'text': ['text']},
        'propertyDefinitions': {f'{name}.apikey': definition},
        'properties': [],
        'icon': 'x.svg',
        'credentials': credentials,
    }


@pytest.fixture
def real_store(tmp_path, monkeypatch):
    """Serve the given definitions through the real engine's bindings; yields (serve, warnings)."""
    pytest.importorskip('engLib')
    from ai.egress import credential_types as types_module

    warnings = []
    for state in ('_nodes', '_providers', '_definitions', '_schemas', '_index', '_on_disk'):
        monkeypatch.setattr(node_store, state, {})
    monkeypatch.setattr(node_store, '_started', False)
    # raising=False: absent on a store older than the reason it keeps, so only the tests of the reason fail there
    monkeypatch.setattr(node_store, '_unavailable', None, raising=False)
    monkeypatch.setattr(node_store, 'warning', warnings.append)
    monkeypatch.setattr(node_store.node_release, 'nodes_dir', lambda: str(tmp_path))
    monkeypatch.setattr(types_module, '_answer', None)
    monkeypatch.setattr(types_module, '_built', None)

    def serve(served: dict) -> None:
        index = {
            'contract': CONST_NODES_CONTRACT,
            'nodes': {
                name: {
                    'sha256': name,
                    'services': {'services.json': json.dumps(definition)},
                    'icons': {'x.svg': '<svg/>'},
                }
                for name, definition in served.items()
            },
        }
        monkeypatch.setattr(node_store.account, 'node_index', lambda: index)
        node_store.start()

    yield serve, warnings
    types_module.forget_credential_types()


def test_an_installed_servers_served_nodes_reach_the_real_engine_and_the_servers_types(real_store):
    """
    An installed server walks only the nodes it carries; its build's Python nodes are served, through the real engine.

    Two served nodes of a type only they declare: the store serves both, the server's credential types hold the
    type, and nothing built before the store read its index is kept.
    """
    import rocketlib

    from ai.egress import credential_types as types_module

    serve, warnings = real_store
    assert 'servedonly' not in types_module.load_credential_types()
    assert types_module._answer is None

    serve({'served_only_a': _served_node('served_only_a'), 'served_only_b': _served_node('served_only_b')})

    assert node_store.started() and warnings == []
    assert len(node_store.custom()) == 2
    listed = rocketlib.IJson.toDict(rocketlib.getServiceDefinitions(node_store.custom(), True))['services']
    assert {'served_only_a', 'served_only_b'} <= set(listed)
    types = types_module.load_credential_types()
    assert 'servedonly' in types and types['servedonly']['label'] == 'Served only'
    assert 'servedonly' in types_module.credential_types()


def test_of_two_served_nodes_defining_a_field_otherwise_the_later_by_name_is_dropped_and_the_rest_served(real_store):
    serve, warnings = real_store
    plain = {'type': 'string', 'title': 'Key'}
    serve(
        {
            'served_conflict_a': _served_node('served_conflict_a', 'servedpair'),
            'served_conflict_b': _served_node('served_conflict_b', 'servedpair', key=plain),
            'served_other': _served_node('served_other'),
        }
    )
    assert node_store.served('served_conflict_a') is not None and node_store.served('served_other') is not None
    assert node_store.served('served_conflict_b') is None
    (said,) = warnings
    assert said.startswith('NODE_REFUSED: served_conflict_b is not served: ') and '"apikey"' in said


def test_a_served_node_that_only_references_a_type_is_refused_and_its_declarer_served(real_store):
    # Placed by a run, its folder would be walked with no declarer of the type on disk, and no engine would start
    serve, warnings = real_store
    serve(
        {
            'served_a_ref': _served_node('served_a_ref', 'servedref', declares=False),
            'served_b_decl': _served_node('served_b_decl', 'servedref'),
        }
    )
    assert node_store.served('served_a_ref') is None and node_store.served('served_b_decl') is not None
    assert warnings == [
        'NODE_REFUSED: served_a_ref is not served: its credentials block declares no form for the type it uses '
        '(servedref)'
    ]


def test_one_malformed_served_node_among_good_ones_is_the_only_one_dropped(real_store):
    serve, warnings = real_store
    serve(
        {
            'served_good_a': _served_node('served_good_a'),
            'served_malformed': _served_node('served_malformed', 'servedbroken', key=5),
            'served_good_b': _served_node('served_good_b'),
        }
    )
    assert node_store.served('served_good_a') is not None and node_store.served('served_good_b') is not None
    assert node_store.served('served_malformed') is None
    (said,) = warnings
    assert said.startswith('NODE_REFUSED: served_malformed is not served: ') and 'is not an object' in said
