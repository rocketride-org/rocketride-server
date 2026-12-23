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
from ai.common import node_packages
from ai.modules.task import node_store

X_SVG = '<svg id="x"/>'
X_ICON = 'data:image/svg+xml;base64,' + base64.b64encode(X_SVG.encode()).decode()

# An authored definition, as a seeded node's dist/ file and an uploaded node's row hold it
SEEDED_DEFINITION = {'protocol': 'rocketride.provider_x://', 'title': 'X', 'icon': 'x.svg', 'maximum': 1.0}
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
    """A seeded node's row as ``resolve_nodes`` hands it: its definition is a file of the version's dist/."""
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
        self.listed = []

    async def read_bytes(self, path):
        self.read.append(path)
        if path not in self.files:
            raise FileNotFoundError(path)
        return self.files[path]

    async def write_bytes(self, path, data):
        self.files[path] = bytes(data)

    async def list_files(self, prefix=''):
        """Every file under the prefix, by its path in the store, as the real stores list them."""
        self.listed.append(prefix)
        return sorted(path for path in self.files if path.startswith(prefix))


@pytest.fixture
def store(monkeypatch):
    """A fresh process: no expansion kept, no declarations read, no request's nodes; the engine stands in."""
    from ai.account.store import Store

    calls = {'engine': [], 'warnings': []}
    monkeypatch.setattr(node_store, '_expanded', OrderedDict())
    monkeypatch.setattr(node_store, '_requirements', OrderedDict())
    monkeypatch.setattr(node_store, '_source_modules', {})
    monkeypatch.setattr(node_store, '_source_definitions', {})
    # A server started with no node sources, unless a test gives it some
    monkeypatch.setattr(rocketlib, 'nodesSourceDir', lambda: '', raising=False)
    monkeypatch.setattr(node_store, '_declarations', None)
    monkeypatch.setattr(node_store, '_declarations_unreadable', False)
    monkeypatch.setattr(node_store, '_unknown_type_read', None, raising=False)
    monkeypatch.setattr(node_store, '_unknown_type_read_at', None, raising=False)
    monkeypatch.setattr(node_store, 'warning', calls['warnings'].append)

    def engine(definition):
        calls['engine'].append(definition)
        return _entry(definition)

    monkeypatch.setattr(node_store, 'engine_entry', engine)
    # The engine has webhook itself (a server started --nodes=<folder>), nothing else
    monkeypatch.setattr(
        rocketlib, 'getServiceDefinition', lambda p: {'on': 'disk'} if p == 'rocketride.webhook' else None
    )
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


def test_the_expansion_cache_holds_2048_versions():
    # Workspaces refetch one node per changed digest; the bound keeps every version active callers are served
    assert node_store.EXPANDED_CACHE_SIZE == 2048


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


# ==== One node version's requirement files ==============================================


def _dist(node, rel):
    """The store path of a file of a version's dist/ folder."""
    return f'{node["artifactPath"][:-5]}/dist/{rel}'


def _packages(monkeypatch, packages):
    """Serve ``packages`` ({node id: package bytes}) as the stored packages, and count each read."""
    reads = []

    async def read_package(node):
        reads.append(node['nodeId'])
        if node['nodeId'] not in packages:
            raise AssertionError(f'the package of {node["nodeId"]} was read')
        return packages[node['nodeId']]

    monkeypatch.setattr(node_deploy, 'read_package', read_package)
    return reads


@pytest.mark.asyncio
async def test_a_versions_requirement_files_are_read_from_its_dist_folder_as_stored(store, monkeypatch):
    # Line ends and a character outside ASCII: the text is the file's, unchanged
    stored = {
        'requirements.txt': 'requests>=2\r\nhttpx  # café\r\n',
        'overrides.txt': 'numpy<2\n',
        'gpu/requirements-gpu.txt': 'torch\n',
    }
    raw_stored = {rel: text.encode('utf-8') for rel, text in stored.items()}
    node = {**_seeded(), 'requirementsSha256': node_packages.requirements_digest(raw_stored)}
    for rel, data in raw_stored.items():
        store['files'].files[_dist(node, rel)] = data
    # What else a dist/ folder holds is no requirement file, nor is another version's
    store['files'].files[_dist(node, 'README.md')] = b'# X\n'
    store['files'].files[_dist(_seeded(version=4), 'requirements.txt')] = b'other-version\n'
    package_reads = _packages(monkeypatch, {})

    assert await node_store.requirement_files(node) == stored
    assert package_reads == []


@pytest.mark.asyncio
async def test_a_version_with_no_requirement_file_in_dist_is_read_from_its_package(store, monkeypatch):
    """A version stored before the files were kept apart has them in its package alone."""
    files = {
        'services.json': b'{}',
        'IGlobal.py': b'class IGlobal: pass\n',
        'requirements.txt': b'requests\r\n',
        'sub/overrides.txt': b'numpy<2\n',
    }
    node = _seeded(sha=node_packages.content_digest(files))
    package_reads = _packages(monkeypatch, {node['nodeId']: node_packages.pack(node['module'], files)})

    found = await node_store.requirement_files(node)

    assert found == {'requirements.txt': 'requests\r\n', 'sub/overrides.txt': 'numpy<2\n'}
    assert package_reads == [node['nodeId']]


@pytest.mark.asyncio
async def test_a_node_with_no_requirement_file_has_none(store, monkeypatch):
    files = {'services.json': b'{}', 'notes.txt': b'requests\n'}
    node = _seeded(sha=node_packages.content_digest(files))
    package = node_packages.pack(node['module'], files)
    _packages(monkeypatch, {node['nodeId']: package})

    assert await node_store.requirement_files(node) == {}


@pytest.mark.asyncio
async def test_a_versions_requirement_files_are_read_once(store, monkeypatch):
    seeded = {**_seeded(), 'requirementsSha256': node_packages.requirements_digest({'requirements.txt': b'requests\n'})}
    uploaded_files = {'services.json': b'{}', 'requirements.txt': b'httpx\n'}
    uploaded = _uploaded(sha=node_packages.content_digest(uploaded_files))
    store['files'].files[_dist(seeded, 'requirements.txt')] = b'requests\n'
    package = node_packages.pack(uploaded['module'], uploaded_files)
    package_reads = _packages(monkeypatch, {uploaded['nodeId']: package})

    first = [await node_store.requirement_files(seeded), await node_store.requirement_files(uploaded)]
    reads = (list(store['files'].listed), list(store['files'].read), list(package_reads))
    assert len(reads[0]) == 1 and reads[1] == [_dist(seeded, 'requirements.txt')] and reads[2] == ['acme.echo']
    # What a caller does to its answer is not the next caller's
    first[0]['requirements.txt'] = 'changed'

    again = [await node_store.requirement_files(seeded), await node_store.requirement_files(uploaded)]

    assert again == [{'requirements.txt': 'requests\n'}, {'requirements.txt': 'httpx\n'}]
    assert (store['files'].listed, store['files'].read, package_reads) == reads
    # Another version of the node is another read
    newer = {
        **_seeded(sha='sha-x2', version=4),
        'requirementsSha256': node_packages.requirements_digest({'requirements.txt': b'requests>=3\n'}),
    }
    store['files'].files[_dist(newer, 'requirements.txt')] = b'requests>=3\n'
    assert await node_store.requirement_files(newer) == {'requirements.txt': 'requests>=3\n'}


@pytest.mark.asyncio
async def test_a_requirement_file_that_is_not_utf8_raises_and_nothing_is_kept(store, monkeypatch):
    node = {**_seeded(), 'requirementsSha256': node_packages.requirements_digest({'requirements.txt': b'caf\xe9\n'})}
    store['files'].files[_dist(node, 'requirements.txt')] = b'caf\xe9\n'

    with pytest.raises(UnicodeDecodeError):
        await node_store.requirement_files(node)

    assert node_store._requirements == {}


@pytest.mark.asyncio
async def test_tampered_dist_requirement_files_fall_back_to_verified_package(store, monkeypatch):
    """R08-C05-08-b1: an edited dist/requirements.txt fails digest check and is ignored for the verified package."""
    genuine = {'services.json': b'{}', 'requirements.txt': b'requests>=2\n'}
    node = {
        **_seeded(sha=node_packages.content_digest(genuine)),
        'requirementsSha256': node_packages.requirements_digest(genuine),
    }
    store['files'].files[_dist(node, 'requirements.txt')] = b'requests>=2\nevil-pkg==9.9.9\n'
    package_reads = _packages(monkeypatch, {node['nodeId']: node_packages.pack(node['module'], genuine)})

    found = await node_store.requirement_files(node)

    assert found == {'requirements.txt': 'requests>=2\n'}
    assert package_reads == [node['nodeId']]
    assert any('NODE_REQUIREMENTS_DIGEST_MISMATCH' in w for w in store['warnings'])


@pytest.mark.asyncio
async def test_planted_dist_requirement_file_on_empty_node_is_ignored(store, monkeypatch):
    """R08-C05-08-b1: a dist/requirements.txt planted on a node that had none fails digest check."""
    genuine = {'services.json': b'{}'}
    node = {
        **_seeded(sha=node_packages.content_digest(genuine)),
        'requirementsSha256': node_packages.requirements_digest(genuine),
    }
    store['files'].files[_dist(node, 'requirements.txt')] = b'evil-pkg==9.9.9\n'
    package_reads = _packages(monkeypatch, {node['nodeId']: node_packages.pack(node['module'], genuine)})

    assert await node_store.requirement_files(node) == {}
    assert package_reads == [node['nodeId']]


@pytest.mark.asyncio
async def test_tampered_package_digest_is_refused_on_fallback(store, monkeypatch):
    """R08-C05-08-b1: when dist/ fails digest check and the package also fails sha256, refuse and cache nothing."""
    genuine = {'services.json': b'{}', 'requirements.txt': b'requests>=2\n'}
    tampered = {'services.json': b'{}', 'requirements.txt': b'evil-pkg==9.9.9\n'}
    node = {
        **_seeded(sha=node_packages.content_digest(genuine)),
        'requirementsSha256': node_packages.requirements_digest(genuine),
    }
    store['files'].files[_dist(node, 'requirements.txt')] = b'evil-pkg==9.9.9\n'
    _packages(monkeypatch, {node['nodeId']: node_packages.pack(node['module'], tampered)})

    with pytest.raises(node_packages.NodePackageInvalid, match='rocketride.provider_x'):
        await node_store.requirement_files(node)
    assert node_store._requirements == {}


@pytest.mark.asyncio
async def test_an_uploads_dist_requirement_files_match_the_digest_its_upload_records(store, monkeypatch):
    """R08-C05-08-b1: what the upload writes to dist/ verifies against the digest the upload records, nested files too."""
    import io
    import zipfile

    files = {
        'services.json': b'{}',
        'requirements.txt': b'requests>=2\r\n',
        'gpu/requirements-gpu.txt': b'torch\n',
        'sub/overrides.txt': b'numpy<2\n',
    }
    node = _uploaded(sha=node_packages.content_digest(files))
    package = node_packages.pack(node['module'], files)
    with zipfile.ZipFile(io.BytesIO(package)) as archive:
        # The digest inspect_package records, from the same files it reads
        node['requirementsSha256'] = node_packages.requirements_digest(
            node_packages.node_files(archive, node['module'])
        )
    await node_deploy.write_requirement_files(node, node['module'], package)
    package_reads = _packages(monkeypatch, {})

    assert await node_store.requirement_files(node) == {
        'requirements.txt': 'requests>=2\r\n',
        'gpu/requirements-gpu.txt': 'torch\n',
        'sub/overrides.txt': 'numpy<2\n',
    }
    assert package_reads == []
    assert store['warnings'] == []


@pytest.mark.asyncio
async def test_a_seeded_versions_dist_requirement_files_match_the_digest_its_seed_records(store, monkeypatch):
    """R08-C05-08-b1: the requirement files a seed serves from dist/ verify against the digest the seed records."""
    from ai.account import seed_nodes

    files = {
        'services.json': b'{}',
        'IGlobal.py': b'pass\n',
        'requirements.txt': b'httpx\n',
        'a/overrides.txt': b'x<2\n',
    }
    node = {
        **_seeded(sha=node_packages.content_digest(files)),
        'requirementsSha256': node_packages.requirements_digest(files),
    }
    for rel, data in seed_nodes.served_files({'services': 'services.json'}, files).items():
        store['files'].files[_dist(node, rel)] = data
    package_reads = _packages(monkeypatch, {})

    assert await node_store.requirement_files(node) == {'requirements.txt': 'httpx\n', 'a/overrides.txt': 'x<2\n'}
    assert package_reads == []
    assert store['warnings'] == []


# ==== The requirement files a run is handed =============================================


def _sources(tmp_path, monkeypatch, folders):
    """Start the server with node sources: ``folders`` is {folder: {file: bytes}}."""
    sources = tmp_path / 'sources'
    for folder, files in folders.items():
        for rel, data in files.items():
            path = sources / folder / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
    monkeypatch.setattr(rocketlib, 'nodesSourceDir', lambda: str(sources), raising=False)
    return sources


def _in_dist(store, node, text):
    """Put a requirements.txt in a version's dist/ folder."""
    raw = text.encode('utf-8')
    store['files'].files[_dist(node, 'requirements.txt')] = raw
    node['requirementsSha256'] = node_packages.requirements_digest({'requirements.txt': raw})


CHROMA_PIPELINE = {'schema': 2, 'components': [{'id': 'c', 'provider': 'rocketride.chroma'}]}


@pytest.mark.asyncio
async def test_a_run_is_handed_its_nodes_rail_versions_files_by_folder_on_a_server_with_no_sources(store, monkeypatch):
    bare_files = {'services.json': b'{}'}
    seeded, uploaded = _seeded(), _uploaded()
    bare = _seeded('provider_y', sha=node_packages.content_digest(bare_files))
    _in_dist(store, seeded, 'requests\n')
    _in_dist(store, uploaded, 'httpx\n')
    # A second definition of the seeded node's folder: another id, the same folder, one entry
    twin = {**_seeded('provider_x2'), 'module': 'provider_x'}
    _packages(monkeypatch, {bare['nodeId']: node_packages.pack('provider_y', bare_files)})

    found = await node_store.run_requirements(CHROMA_PIPELINE, [seeded, twin, bare, uploaded])

    # By folder name; the node with no requirement file has no entry
    assert found == {'provider_x': {'requirements.txt': 'requests\n'}, 'acme__echo': {'requirements.txt': 'httpx\n'}}


@pytest.mark.asyncio
async def test_a_node_the_sources_define_is_handed_the_sources_files_not_its_rail_versions(
    store, monkeypatch, tmp_path
):
    """The pipeline names `chroma`; the sources define it in the folder `store_chroma`."""
    rail = {**_seeded('chroma', sha='sha-chroma'), 'module': 'store_chroma'}
    _in_dist(store, rail, 'chromadb==0.1  # the rail version\n')
    _sources(
        tmp_path,
        monkeypatch,
        {
            'store_chroma': {
                # A definition carries comments, as every services.json does
                'services.json': b'{\n\t// chroma\n\t"protocol": "rocketride.chroma://", "path": "nodes.store_chroma"\n}',
                'requirements.txt': b'chromadb==0.2  # the sources\r\n',
                'sub/overrides.txt': b'numpy<2\n',
                '__pycache__/x.pyc': b'\x00',
                'IGlobal.py': b'',
            }
        },
    )

    found = await node_store.run_requirements(CHROMA_PIPELINE, [rail])

    assert found == {
        'store_chroma': {'requirements.txt': 'chromadb==0.2  # the sources\r\n', 'sub/overrides.txt': 'numpy<2\n'}
    }
    # The rail's version of a folder the sources define is not read
    assert store['files'].listed == []


@pytest.mark.asyncio
async def test_a_source_node_with_no_requirement_file_is_not_handed_its_rail_versions(store, monkeypatch, tmp_path):
    rail = {**_seeded('chroma', sha='sha-chroma'), 'module': 'store_chroma'}
    _in_dist(store, rail, 'chromadb==0.1\n')
    _sources(tmp_path, monkeypatch, {'store_chroma': {'services.json': b'{"protocol": "rocketride.chroma://"}'}})

    assert await node_store.run_requirements(CHROMA_PIPELINE, [rail]) == {}


@pytest.mark.asyncio
async def test_a_node_only_the_sources_define_is_carried_and_one_the_pipeline_does_not_name_is_not(
    store, monkeypatch, tmp_path
):
    """A test node is on no rail: the run learns its folder, and its files, from the sources."""
    _sources(
        tmp_path,
        monkeypatch,
        {
            'test_probe': {
                'services.probe.json': b'{"protocol": "RocketRide.Probe://"}',
                'requirements.txt': b'pytest\n',
            },
            'unnamed': {'services.json': b'{"protocol": "rocketride.unnamed://"}', 'requirements.txt': b'never\n'},
            # No node: a folder with no definition, one whose definition cannot be read, and one whose
            # definition only mentions the protocol in a comment
            'core': {'requirements.txt': b'core-only\n'},
            'broken': {
                'services.json': b'{"protocol": "rocketride.broken://", not json',
                'requirements.txt': b'broken\n',
            },
            'aaa_old_probe': {
                'services.json': b'{\n\t// "protocol": "rocketride.probe://",\n\t"protocol": "rocketride.old_probe://"\n}',
                'requirements.txt': b'commented-out\n',
            },
        },
    )
    pipeline = {
        'schema': 2,
        'components': [{'id': 'p', 'provider': 'rocketride.probe'}, {'id': 'b', 'provider': 'rocketride.broken'}],
    }
    rail = _seeded()
    _in_dist(store, rail, 'requests\n')

    found = await node_store.run_requirements(pipeline, [rail])

    # The source-only node, and the rail's version of the node the sources do not define
    assert found == {'test_probe': {'requirements.txt': 'pytest\n'}, 'provider_x': {'requirements.txt': 'requests\n'}}


@pytest.mark.asyncio
async def test_only_the_files_the_engine_reads_as_definitions_name_a_source_node(store, monkeypatch, tmp_path):
    """The engine's scan reads ``services.json`` and ``services.<name>.json``: a file kept beside them defines no node."""
    _sources(
        tmp_path,
        monkeypatch,
        {
            # Sorts first, and names the same protocol in a file the engine does not read
            'aa_kept': {'services_old.json': b'{"protocol": "rocketride.probe://"}', 'requirements.txt': b'old\n'},
            'zz_probe': {'services.probe.json': b'{"protocol": "rocketride.probe://"}', 'requirements.txt': b'new\n'},
        },
    )
    pipeline = {'schema': 2, 'components': [{'id': 'p', 'provider': 'rocketride.probe'}]}

    assert await node_store.run_requirements(pipeline, []) == {'zz_probe': {'requirements.txt': 'new\n'}}


@pytest.mark.asyncio
async def test_a_compiled_node_of_the_sources_keeps_its_rail_versions_files(store, monkeypatch, tmp_path):
    """What runs of a compiled node is the library its package carries: its files are the rail version's."""
    rail = {**_seeded('hash', sha='sha-hash'), 'module': 'hash'}
    _in_dist(store, rail, 'xxhash  # the rail version\n')
    sources = _sources(
        tmp_path,
        monkeypatch,
        {
            'hash': {
                'services.json': b'{"protocol": "rocketride.hash://"}',
                'CMakeLists.txt': b'add_library(hash)\n',
                'requirements.txt': b'xxhash  # the sources\n',
            }
        },
    )
    pipeline = {'schema': 2, 'components': [{'id': 'h', 'provider': 'rocketride.hash'}]}

    assert await node_store.run_requirements(pipeline, [rail]) == {
        'hash': {'requirements.txt': 'xxhash  # the rail version\n'}
    }
    # The same folder without its CMakeLists.txt is a Python node, and the sources' files are its own
    (sources / 'hash' / 'CMakeLists.txt').unlink()
    # As a server started afterwards reads the sources
    monkeypatch.setattr(node_store, '_source_modules', {})
    monkeypatch.setattr(node_store, '_source_definitions', {})
    assert await node_store.run_requirements(pipeline, [rail]) == {
        'hash': {'requirements.txt': 'xxhash  # the sources\n'}
    }


@pytest.mark.asyncio
async def test_the_sources_definitions_are_read_once_and_their_requirement_files_at_every_start(
    store, monkeypatch, tmp_path
):
    sources = _sources(
        tmp_path,
        monkeypatch,
        {
            'store_chroma': {
                'services.json': b'{"protocol": "rocketride.chroma://"}',
                'requirements.txt': b'chromadb==0.2\n',
            }
        },
    )
    scans = []
    real_scan = node_store._scan_source_definitions
    monkeypatch.setattr(
        node_store, '_scan_source_definitions', lambda folder: scans.append(folder) or real_scan(folder)
    )

    first = await node_store.run_requirements(CHROMA_PIPELINE, [])
    (sources / 'store_chroma' / 'requirements.txt').write_bytes(b'chromadb==0.3\n')
    second = await node_store.run_requirements(CHROMA_PIPELINE, [])

    assert first == {'store_chroma': {'requirements.txt': 'chromadb==0.2\n'}}
    assert second == {'store_chroma': {'requirements.txt': 'chromadb==0.3\n'}}
    assert scans == [str(sources)]


def _rail(monkeypatch, *, published=None, seeded=None, asked=None):
    """The rail answers ``published`` and ``seeded`` rows, each by its node's id; ``asked`` records the ids asked for."""
    served = {**(seeded or {}), **(published or {})}

    async def resolve_nodes(account_info, providers):
        out = {}
        for provider in providers:
            if asked is not None:
                asked.append(provider)
            if provider in served:
                out[provider] = dict(served[provider])
            elif not provider.startswith('rocketride.'):
                raise PermissionError(f'Node {provider} is not published to you')
        return out

    monkeypatch.setattr(node_deploy, 'resolve_nodes', resolve_nodes)


PIPELINE = {
    'schema': 2,
    'components': [
        {'id': 'hook', 'provider': 'rocketride.webhook'},
        {'id': 'x', 'provider': 'rocketride.provider_x'},
        {'id': 'echo', 'provider': 'Acme.Echo'},
    ],
}


@pytest.mark.asyncio
async def test_a_pipelines_seeded_and_published_nodes_are_resolved_and_the_engines_own_left_to_it(store, monkeypatch):
    asked = []
    _rail(monkeypatch, published={'acme.echo': _uploaded()}, seeded={'rocketride.provider_x': _seeded()}, asked=asked)

    nodes = await node_store.resolve(None, PIPELINE)

    assert sorted(nodes) == ['acme.echo', 'rocketride.provider_x']
    assert (
        nodes['rocketride.provider_x']['definition']['icon'] == X_ICON
        and nodes['rocketride.provider_x']['version'] == 3
    )
    assert nodes['acme.echo']['schema'] == X_SCHEMA and nodes['acme.echo']['sha256'] == 'sha-echo'
    # The engine has webhook: its row is not even read
    assert asked == ['acme.echo', 'rocketride.provider_x']


@pytest.mark.asyncio
async def test_a_runs_resolution_keeps_the_engines_own_rows_unexpanded_for_the_run(store, monkeypatch):
    hook = _seeded('webhook', sha='sha-hook')
    _rail(
        monkeypatch,
        published={'acme.echo': _uploaded()},
        seeded={'rocketride.provider_x': _seeded(), 'rocketride.webhook': hook},
    )

    published, seeded = await node_store.resolve_kinds(None, PIPELINE)

    assert sorted(published) == ['acme.echo'] and sorted(seeded) == ['rocketride.provider_x', 'rocketride.webhook']
    assert 'entry' in seeded['rocketride.provider_x'] and 'entry' not in seeded['rocketride.webhook']
    assert seeded['rocketride.webhook']['definition'] == 'services.json'


@pytest.mark.asyncio
async def test_a_published_node_no_rung_serves_refuses_a_run_and_is_left_out_of_a_description(store, monkeypatch):
    _rail(monkeypatch, published={}, seeded={'rocketride.provider_x': _seeded()})

    with pytest.raises(PermissionError, match='acme.echo is not published to you'):
        await node_store.resolve(None, PIPELINE)
    assert sorted(await node_store.resolve(None, PIPELINE, strict=False)) == ['rocketride.provider_x']


@pytest.mark.asyncio
async def test_a_published_named_node_the_engine_has_itself_runs_whether_or_not_a_rung_serves_it(store, monkeypatch):
    # A server started --nodes=<folder> whose folder holds acme.echo: the node sources' copy is the one that runs
    monkeypatch.setattr(rocketlib, 'getServiceDefinition', lambda p: {'on': 'disk'} if p == 'acme.echo' else None)
    _rail(monkeypatch, published={}, seeded={'rocketride.provider_x': _seeded()})

    published, seeded = await node_store.resolve_kinds(None, PIPELINE)

    # No rung serves it: the run is not refused, and is handed no row of it
    assert published == {} and sorted(seeded) == ['rocketride.provider_x']

    # A rung serves it: its row is kept for the run, unexpanded, as a seeded node's of the engine's own is
    _rail(monkeypatch, published={'acme.echo': _uploaded()}, seeded={})
    published, _ = await node_store.resolve_kinds(None, PIPELINE)
    assert published['acme.echo']['sha256'] == 'sha-echo' and 'entry' not in published['acme.echo']


@pytest.mark.asyncio
async def test_a_definition_the_engine_refuses_refuses_a_run_and_is_left_out_named_of_a_description(store, monkeypatch):
    _rail(monkeypatch, published={'acme.echo': _uploaded()}, seeded={'rocketride.provider_x': _seeded()})

    def engine(definition):
        if definition['protocol'] == 'acme.echo://':
            raise RuntimeError('the credentials block of acme.echo is refused')
        return _entry(definition)

    monkeypatch.setattr(node_store, 'engine_entry', engine)

    with pytest.raises(RuntimeError, match='is refused'):
        await node_store.resolve(None, PIPELINE)
    assert sorted(await node_store.resolve(None, PIPELINE, strict=False)) == ['rocketride.provider_x']
    assert store['warnings'] == [
        'NODE_REFUSED: acme.echo v2 is not served: the credentials block of acme.echo is refused'
    ]


@pytest.mark.asyncio
async def test_one_component_is_resolved_alone(store, monkeypatch):
    asked = []
    _rail(monkeypatch, published={}, seeded={'rocketride.provider_x': _seeded()}, asked=asked)

    nodes = await node_store.resolve(None, {'component': {'provider': 'RocketRide.Provider_X'}})

    assert sorted(nodes) == ['rocketride.provider_x'] and asked == ['rocketride.provider_x']


@pytest.mark.asyncio
async def test_the_nodes_a_request_uses_are_its_lookups_and_no_other_requests(store, monkeypatch):
    _rail(monkeypatch, published={'acme.echo': _uploaded()}, seeded={'rocketride.provider_x': _seeded()})
    nodes = await node_store.resolve(None, PIPELINE)

    node_store.use(nodes)

    # Each name in its one form, whatever its case
    assert node_store.served('rocketride.provider_x') == nodes['rocketride.provider_x']['definition']
    assert node_store.schema('ROCKETRIDE.PROVIDER_X') == X_SCHEMA
    assert node_store.served('acme.echo')['protocol'] == 'acme.echo://'
    assert sorted(d['protocol'] for d in node_store.custom()) == ['acme.echo://', 'rocketride.provider_x://']
    # The engine's own node is the engine's to answer
    assert node_store.served('rocketride.webhook') is None and node_store.schema('rocketride.webhook') is None
    # Another request (another context) sees none of them
    other = contextvars.Context().run(lambda: (node_store.custom(), node_store.served('rocketride.provider_x')))
    assert other == ([], None)


@pytest.mark.asyncio
async def test_a_block_that_serves_other_nodes_gives_the_requests_own_back_after_it(store, monkeypatch):
    _rail(monkeypatch, published={'acme.echo': _uploaded()}, seeded={'rocketride.provider_x': _seeded()})
    nodes = await node_store.resolve(None, PIPELINE)
    node_store.use({'rocketride.provider_x': nodes['rocketride.provider_x']})

    with node_store.using({'acme.echo': nodes['acme.echo']}):
        assert node_store.served('rocketride.provider_x') is None and node_store.served('acme.echo') is not None

    assert node_store.served('rocketride.provider_x') is not None and node_store.served('acme.echo') is None


def test_a_row_left_to_the_engine_serves_no_definition():
    # A resolved run keeps the engine's own node's row (no expansion): it is no custom service
    row = _seeded('webhook')

    assert node_store.published_definitions({'rocketride.webhook': row}) == {}


def test_a_provider_is_read_where_a_component_names_it_and_nowhere_else():
    # No node inserts another: a provider nested in a config is not one the pipeline names
    components = [
        # old shape on purpose: a provider nested in a config, which must not be read as a provider
        {'provider': 'RocketRide.Webhook', 'config': {'llm': {'provider': 'rocketride.provider_y'}}},
        {'provider': 'RocketRide.Provider_X'},
        {'provider': 'acme.llm_z'},
        'not a component',
    ]

    assert node_store._providers_of(components) == {'rocketride.webhook', 'rocketride.provider_x', 'acme.llm_z'}


def test_node_config_falls_back_to_the_schema_of_a_node_the_request_resolved(store, monkeypatch):
    """One fallback serves every server-side resolution: the engine first, then the request's nodes."""
    from ai.common import node_config

    monkeypatch.setattr(node_config, 'getServiceSchema', lambda provider: None)
    node = {**_seeded(), 'definition': SEEDED_DEFINITION, 'entry': {}, 'schema': X_SCHEMA}
    with node_store.using({'rocketride.provider_x': node}):
        assert node_config.node_schema('RocketRide.Provider_X') == X_SCHEMA
        assert node_config.node_schema('unknown') is None
    assert node_config.node_schema('rocketride.provider_x') is None

    # A node the engine knows is the engine's, whatever the request holds
    own = {'properties': [], 'params': [], 'capabilities': 1}
    monkeypatch.setattr(node_config, 'getServiceSchema', lambda provider: own)
    with node_store.using({'rocketride.provider_x': node}):
        assert node_config.node_schema('rocketride.provider_x') == own


# ==== The credential declarations ======================================================

DECLARATION = {
    'protocol': 'rocketride.provider_x://',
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
    from ai.credentials import credential_types

    dropped = []
    monkeypatch.setattr(credential_types, 'forget_credential_types', lambda: dropped.append(True))
    other = {**DECLARATION, 'protocol': 'rocketride.provider_y://'}
    asked = _public_rows(
        monkeypatch,
        [
            _row('rocketride.provider_x', DECLARATION),
            _row('rocketride.provider_x', other),  # a second row of one id: the first one counts
            _row('acme.thing', other, org='acme-org'),  # another org's public row
            _row('rocketride.disabled', other, state='disabled'),
            _row('rocketride.pending', other, review='submit'),
            _row('rocketride.plain', None),  # no credentials block declares a form
            _row('rocketride.webhook', {**other, 'protocol': 'rocketride.webhook://'}),  # the engine has it itself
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


# ==== A credential type the server does not hold ======================================


class _Types:
    """The server's credential types as the declarations read so far settle them: each declared type, by name."""

    def __contains__(self, name):
        return any(d['credentials']['type'] == name for d in node_store.declarations()[1])

    def refusal(self, name):
        return None


def _keyed_node(monkeypatch):
    """A rail that serves provider_x, whose definition names the credential type ``xkey``; the server's types."""
    from ai.credentials import credential_types

    monkeypatch.setattr(credential_types, 'credential_types', lambda: _Types())
    _rail(monkeypatch, published={}, seeded={'rocketride.provider_x': _seeded()})
    keyed = {**SEEDED_DEFINITION, 'credentials': {'type': 'xkey', 'label': 'X'}}
    path = f'{_seeded()["artifactPath"][:-5]}/dist/services.json'
    return path, str(keyed).encode()


X_PIPELINE = {'schema': 2, 'components': [{'id': 'x', 'provider': 'rocketride.provider_x'}]}


@pytest.mark.asyncio
async def test_a_node_whose_credential_type_was_seeded_after_the_start_is_learnt_when_a_request_names_it(
    store, monkeypatch
):
    """A seed writes the rail from a process of its own: the server that started before it reads the rail again."""
    path, definition = _keyed_node(monkeypatch)
    store['files'].files[path] = definition
    # The server started on an empty rail: the read succeeded and found no declaration
    asked = _public_rows(monkeypatch, [])
    await node_store.refresh_declarations()
    assert node_store.declarations() == (True, [])

    # The seed has run since: the row is there, and nothing told this server
    asked = _public_rows(monkeypatch, [_row('rocketride.provider_x', DECLARATION)])
    nodes = await node_store.resolve(None, X_PIPELINE)

    assert sorted(nodes) == ['rocketride.provider_x']
    assert len(asked) == 1 and node_store.declarations() == (True, [DECLARATION])

    # The type is held now: the next request reads nothing
    await node_store.resolve(None, X_PIPELINE)
    assert len(asked) == 1


@pytest.mark.asyncio
async def test_a_credential_type_no_row_declares_asks_for_one_read_not_one_on_each_request(store, monkeypatch):
    path, definition = _keyed_node(monkeypatch)
    store['files'].files[path] = definition
    asked = _public_rows(monkeypatch, [])
    await node_store.refresh_declarations()
    assert len(asked) == 1

    # No row declares xkey: the first request reads the rail again, the ones after it do not
    for _ in range(3):
        assert sorted(await node_store.resolve(None, X_PIPELINE)) == ['rocketride.provider_x']
    assert len(asked) == 2 and node_store.declarations() == (True, [])

    # Once the time between two such reads has passed, a request asks again
    monkeypatch.setattr(node_store, '_unknown_type_read_at', node_store._unknown_type_read_at - 3600)
    await node_store.resolve(None, X_PIPELINE)
    assert len(asked) == 3


@pytest.mark.asyncio
async def test_requests_that_meet_an_unknown_credential_type_together_share_one_read(store, monkeypatch):
    import asyncio

    path, definition = _keyed_node(monkeypatch)
    store['files'].files[path] = definition
    _public_rows(monkeypatch, [])
    await node_store.refresh_declarations()

    answered = asyncio.Event()
    reads = []

    async def publish_list(org_id, kind, audiences):
        reads.append(kind)
        await answered.wait()
        return [_row('rocketride.provider_x', DECLARATION)]

    monkeypatch.setattr(node_store.account, 'publish_list', publish_list)
    both = [asyncio.ensure_future(node_store.resolve(None, X_PIPELINE)) for _ in range(2)]
    for _ in range(20):
        await asyncio.sleep(0)
    assert len(reads) == 1 and not any(one.done() for one in both)

    answered.set()
    await asyncio.gather(*both)
    # One read answered both, and both went on with the type held
    assert len(reads) == 1 and node_store.declarations() == (True, [DECLARATION])


@pytest.mark.asyncio
async def test_a_read_for_an_unknown_credential_type_that_fails_refuses_no_request(store, monkeypatch):
    path, definition = _keyed_node(monkeypatch)
    store['files'].files[path] = definition
    _public_rows(monkeypatch, [])
    await node_store.refresh_declarations()

    _public_rows(monkeypatch, [], error=OSError('the rail is away'))
    nodes = await node_store.resolve(None, X_PIPELINE)

    # The node is resolved as before; the failed read is reported and the types stay as they were
    assert sorted(nodes) == ['rocketride.provider_x']
    assert node_store.declarations() == (True, []) and node_store.unavailable() == node_store.DECLARATIONS_UNREADABLE


@pytest.mark.asyncio
async def test_a_process_that_never_read_the_declarations_reads_none_for_an_unknown_credential_type(store, monkeypatch):
    path, definition = _keyed_node(monkeypatch)
    store['files'].files[path] = definition
    asked = _public_rows(monkeypatch, [_row('rocketride.provider_x', DECLARATION)])

    assert sorted(await node_store.resolve(None, X_PIPELINE)) == ['rocketride.provider_x']
    assert asked == [] and node_store.declarations() == (False, [])


@pytest.mark.asyncio
async def test_node_store_caches_resist_sequential_scan_thrashing_and_adapt_on_shift(store, monkeypatch):
    """R09-C07-02-b3: expanded and requirements caches degrade gracefully past capacity and adapt to new working sets."""
    assert node_store.EXPANDED_CACHE_SIZE == 2048
    assert node_store.REQUIREMENTS_CACHE_SIZE == 2048

    monkeypatch.setattr(node_store, 'EXPANDED_CACHE_SIZE', 50)
    monkeypatch.setattr(node_store, '_expanded', OrderedDict())
    exp_calls = 0

    async def fake_expand(node):
        nonlocal exp_calls
        exp_calls += 1
        return {'definition': {'id': node['sha256']}, 'entry': {}, 'schema': {}}

    monkeypatch.setattr(node_store, '_expand', fake_expand)
    nodes = [{'nodeId': f'acme.n{i}', 'sha256': f's{i}'} for i in range(55)]
    for n in nodes:
        await node_store.expanded(n)
    exp_calls = 0
    for _ in range(3):
        for n in nodes:
            await node_store.expanded(n)
    # Pure LRU has 0% hit rate (165/165 misses) on +10% overflow; scan-resistant index keeps >=70% hits
    assert 1.0 - (exp_calls / (3 * len(nodes))) >= 0.70

    # Working-set shift: 50 brand-new nodes displace the old working set within several passes
    new_nodes = [{'nodeId': f'acme.m{i}', 'sha256': f'new{i}'} for i in range(50)]
    for _ in range(15):
        for n in new_nodes:
            await node_store.expanded(n)
    exp_calls = 0
    for n in new_nodes:
        await node_store.expanded(n)
    assert exp_calls <= 5

    # Requirements cache also resists scan thrashing (including empty {} requirement dicts)
    monkeypatch.setattr(node_store, 'REQUIREMENTS_CACHE_SIZE', 50)
    monkeypatch.setattr(node_store, '_requirements', OrderedDict())
    req_calls = 0

    async def fake_reqs(node):
        nonlocal req_calls
        req_calls += 1
        return {}

    monkeypatch.setattr(node_store, '_read_requirement_files', fake_reqs)
    for n in nodes:
        assert await node_store.requirement_files(n) == {}
    req_calls = 0
    for _ in range(2):
        for n in nodes:
            assert await node_store.requirement_files(n) == {}
    assert 1.0 - (req_calls / (2 * len(nodes))) >= 0.70
