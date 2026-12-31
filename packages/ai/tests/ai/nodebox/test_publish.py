# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
An upload whose packages a build box prepares, and what a run is then handed (``ai.account.node_bundle``).

The box is a process of this machine: the real ``bundled.Builder`` behind the real link, with a small host around it.
"""

import asyncio
import hashlib
import os
import re
import socket
import sys
import tempfile
import textwrap
from types import SimpleNamespace

import pytest

from ai.account import account, node_bundle
from ai.common.node_packages import NodePackageInvalid, unpack
from ai.modules.task import node_fetch
from ai.modules.task.launcher.base import Launch

from ..account.test_node_deploy import _add, _conn, _package, _versions, rail  # noqa: F401
from .test_bundle import _wheel

# argv: the folder the box works in, its port, the folder of wheels
HOST = """
import json, os, socket, sys
from ai.nodebox import bundle, wire
from ai.nodebox.host.bundled import Builder

bundle.PYTHON_VERSION = '%d.%d' % sys.version_info[:2]
folder, port, wheels = sys.argv[1:]
said = json.loads(sys.stdin.buffer.readline())
context = wire.link(said['certificate'], said['key'], said['pipeline'], True)
builder = Builder(folder, os.path.join(folder, 'look.py'), ('--no-index', '--find-links', wheels))
listening = socket.create_server(('127.0.0.1', int(port)))
sock = wire.secure(listening.accept()[0], context, True)
wire.Channel(sock, lambda method, args, kwargs, frame: builder.serve(method, args)).serve_forever()
"""

# In place of nodehost.py: the same two options, without the engine's packages it loads a node with
LOOK = """
import importlib, json, os, sys
module = os.environ.get('RR_NODEHOST_MODULE')
if not module:
    folder = os.environ['RR_NODEHOST_BUNDLE']
    sys.path[:0] = [folder, os.path.join(folder, 'site')]
    module = json.load(open(os.path.join(folder, 'bundle.json')))['module']
if '--check' in sys.argv:
    text = open(os.path.join(os.environ['PYTHONPATH'].split(os.pathsep)[0], *module.split('.'), 'IInstance.py')).read()
    print(json.dumps(['this node uses the storage of self.state'] if 'self.state' in text else []))
else:
    print(json.dumps([name for name in vars(importlib.import_module(module + '.IInstance').IInstance) if name[0] != '_']))
"""

NODE = """
import rrdemo

class IInstance:
    def writeText(self, text):
        return rrdemo.VALUE
"""


class _Box(Launch):
    """The box as a launch: a process, whose end removes its folder."""

    ended = False

    @property
    def returncode(self):
        return self.process.returncode

    async def wait(self):
        return await self.process.wait()

    def terminate(self):
        self.process.terminate()

    def kill(self):
        self.process.kill()

    def metrics(self):
        return {}

    async def cleanup(self):
        self.ended = True


class _Launcher:
    """A container runtime, as far as an upload sees one."""

    isolated = True

    def __init__(self, folder, host=HOST):
        self.folder, self.host, self.boxes, self.specs = folder, textwrap.dedent(host), [], []
        self.wheels = str(folder / 'wheels')
        os.makedirs(self.wheels)
        _wheel(self.wheels, 'rrdemo', 'VALUE = 7\n')

    async def start_box(self, spec):
        self.specs.append(spec)
        folder = self.folder / spec.box_id
        folder.mkdir()
        (folder / 'look.py').write_text(LOOK)
        (folder / 'host.py').write_text(self.host)
        with socket.socket() as free:
            free.bind(('127.0.0.1', 0))
            port = free.getsockname()[1]
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            str(folder / 'host.py'),
            str(folder),
            str(port),
            self.wheels,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env={**os.environ, 'PYTHONPATH': os.pathsep.join(path for path in sys.path if path)},
        )
        process.stdin.write(spec.link)
        self.boxes.append(_Box(process, f'127.0.0.1:{port}'))
        return self.boxes[-1]


@pytest.fixture
def launcher(rail, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(tempfile, 'tempdir', str(tmp_path / 'tmp'))
    (tmp_path / 'tmp').mkdir()
    made = _Launcher(tmp_path)
    yield made
    # However the upload went: no box runs, and no archive is left beside the store
    assert all(box.ended and box.returncode is not None for box in made.boxes)
    assert not [name for name in os.listdir(tmp_path / 'tmp') if name.endswith('.rrbox')]


def _uploading(launcher):
    conn = _conn()
    conn._server.custom_node_launcher.return_value = launcher
    return conn


@pytest.mark.asyncio
async def test_an_uploaded_node_gets_a_bundle_and_its_run_a_stand_in_without_its_code(launcher, tmp_path):
    conn = _uploading(launcher)
    package = _package(files={'IInstance.py': NODE, 'requirements.txt': 'rrdemo\n'})
    answer = (await _add(conn, package))['body']

    assert answer['box'] == {'route': 'light', 'reasons': []}
    assert (launcher.specs[0].kind, launcher.specs[0].box_id[:7]) == ('build', 'rr-box-')
    (entry,) = await _versions()
    node = {
        **entry['metadata']['node'],
        **{name: entry[name] for name in ('artifactPath', 'version')},
        'orgId': 'org-1',
    }
    assert node['box']['hooks'] == ['writeText'] and node['box']['base'] == {}
    archive = b''.join([piece async for piece in node_bundle.read_bundle(node)])
    assert (len(archive), hashlib.sha256(archive).hexdigest()) == (node['box']['size'], node['box']['sha256'])

    # A run of it: nothing of the node's own code, and the digest it is told is the one of what it gets
    task = SimpleNamespace(id='t', nodes={}, box_nodes={'acme.echo': node})
    told = (await node_fetch._node_manifests(task, {'nodes': ['acme.echo']}, None)).body['nodes'][0]
    got = await node_fetch._node_fetch(task, {'provider': 'acme.echo'}, None)
    assert told['sha256'] == got.body['sha256'] != node['sha256']
    folder = unpack('acme__echo', got.data, told['sha256'], str(tmp_path / 'nodes'))
    assert set(os.listdir(folder)) == {
        '.rrnode.sha256',
        '__init__.py',
        'IGlobal.py',
        'IInstance.py',
        'services.json',
        'box.json',
    }
    assert 'rrdemo' not in ''.join(open(os.path.join(folder, name)).read() for name in os.listdir(folder))

    # Its version's end is the bundle's too
    await account.deployments_delete_version('org-1', 'acme.echo', 1, {'userId': 'u1'})
    with pytest.raises(Exception, match='(?i)not found|no such'):
        [piece async for piece in node_bundle.read_bundle(node)]


@pytest.mark.asyncio
async def test_an_upload_is_one_of_the_orgs_starts_this_hour(launcher, monkeypatch):
    from ai.modules.task.custom_node_control import CustomNodeControl

    async def policy(org_id, user_id, nodes):
        return {'startsPerHour': 1}

    monkeypatch.setattr(account, 'custom_node_policy', policy)
    conn = _uploading(launcher)
    conn._server._custom_nodes = CustomNodeControl()
    await _add(conn, _package())
    with pytest.raises(PermissionError, match='1 times an hour, uploads included'):
        await _add(conn, _package())
    assert len(launcher.boxes) == 1 and len(await _versions()) == 1


@pytest.mark.asyncio
async def test_a_server_whose_tasks_all_run_in_containers_only_stores_an_upload(launcher):
    conn = _uploading(launcher)
    conn._server._starts_boxes.return_value = False  # a node runs in its task's container there: no bundle is used
    assert 'box' not in (await _add(conn, _package()))['body'] and launcher.boxes == []


@pytest.mark.asyncio
async def test_packages_that_cannot_be_prepared_refuse_the_upload_and_add_no_version(launcher):
    with pytest.raises(NodePackageInvalid, match='rrgone is not|rrgone.*not found'):
        await _add(_uploading(launcher), _package(files={'requirements.txt': 'rrgone\n'}))
    assert await _versions() == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('files', 'why', 'boxes'),
    [
        # Found before its packages are looked at: one that could not be prepared is no reason to refuse it
        ({'IInstance.py': 'class IInstance:\n    a = "self.state"\n', 'requirements.txt': 'rrgone'}, 'self.state', 1),
        ({'IInstance.py': 'import rrgone\n'}, "does not load.*No module named 'rrgone'", 1),
        ({'IEndpoint.py': ''}, 'IEndpoint', 0),
    ],
)
async def test_a_node_a_box_cannot_run_is_kept_for_the_whole_pipeline_with_the_reason(launcher, files, why, boxes):
    answer = (await _add(_uploading(launcher), _package(files=files)))['body']
    assert answer['box']['route'] == 'whole'
    assert re.search(why, answer['box']['reasons'][0])
    assert len(launcher.boxes) == boxes


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('files', 'refused'),
    [
        ({'requirements.txt': 'rrbase==1.0  # an older one\n'}, True),
        ({'requirements.txt': 'rrdemo\nRRBase[extra]>=3\n'}, True),
        ({'requirements.txt': 'rrbase==2.0\n'}, False),
        ({'requirements.txt': 'rrbase>=1.5,<3\n'}, False),
        ({'requirements.txt': 'rrbase\nrrdemo==1.0\n'}, False),
        # Left to the run's install: a package the node's overrides name, and one only some platforms need
        ({'requirements.txt': 'rrbase==1.0\n', 'overrides.txt': 'rrbase==1.0\n'}, False),
        ({'requirements.txt': 'rrbase==1.0; sys_platform == "win32"\n'}, False),
    ],
    ids=['pin', 'range', 'equal pin', 'met range', 'no version', 'override', 'marker'],
)
async def test_a_whole_pipeline_node_may_not_ask_for_another_version_of_an_engine_package(
    launcher, tmp_path, monkeypatch, files, refused
):
    import depends

    (tmp_path / 'base-constraints.txt').write_text('--index-url https://pypi.org/simple\nrrbase==2.0\n    # via x\n')
    monkeypatch.setattr(depends, 'engine_cache_dir', lambda: str(tmp_path))
    adding = _add(_uploading(launcher), _package(files={'IEndpoint.py': '', **files}))
    if not refused:
        assert (await adding)['body']['box']['route'] == 'whole'
        return
    asked = files['requirements.txt'].split()[-1] if 'extra' in files['requirements.txt'] else 'rrbase==1.0'
    sentence = (
        'requirements.txt: rrbase is part of the engine at version 2.0, and a node that runs with its whole '
        f'pipeline cannot change it (asked: {asked}). Remove the version, or use rrbase==2.0'
    )
    with pytest.raises(NodePackageInvalid, match=re.escape(sentence)):
        await adding
    assert await _versions() == []


@pytest.mark.asyncio
async def test_a_node_in_a_container_of_its_own_is_not_held_to_the_engines_packages(launcher, tmp_path, monkeypatch):
    import depends

    (tmp_path / 'base-constraints.txt').write_text('rrdemo==9.0\n')
    monkeypatch.setattr(depends, 'engine_cache_dir', lambda: str(tmp_path))
    package = _package(files={'IInstance.py': NODE, 'requirements.txt': 'rrdemo==1.0\n'})
    assert (await _add(_uploading(launcher), package))['body']['box']['route'] == 'light'


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'host',
    [
        'raise SystemExit(3)',
        # A box that names a method the engine does not know, and one that announces more than it may send
        HOST.replace('builder.serve(method, args)', "{**(builder.serve(method, args) or {}), 'hooks': ['__del__']}"),
        HOST.replace('builder.serve(method, args)', "'x' * (8 << 20)"),
    ],
    ids=['ends', 'forged hook', 'large frame'],
)
async def test_a_box_that_ends_or_answers_wrongly_adds_no_version(launcher, host):
    launcher.host = textwrap.dedent(host)
    with pytest.raises(node_bundle.BundleUnavailable, match='Nothing was added'):
        await _add(_uploading(launcher), _package())
    assert await _versions() == []


@pytest.mark.asyncio
async def test_a_build_whose_box_cannot_be_removed_is_kept(launcher, monkeypatch):
    """The runtime goes on trying to remove the container: the upload is answered as built, not as failed."""

    async def refused(self):
        self.ended = True
        raise RuntimeError('the daemon did not remove the container')

    monkeypatch.setattr(_Box, 'cleanup', refused)
    answer = (await _add(_uploading(launcher), _package()))['body']
    assert answer['box']['route'] == 'light' and len(await _versions()) == 1


@pytest.mark.asyncio
async def test_an_upload_given_up_while_its_box_ends_adds_no_version(launcher, monkeypatch):
    """The box is seen to its end all the same; the caller that gave up is then not answered as if it had not."""
    ending, go_on = asyncio.Event(), asyncio.Event()

    async def slow(self):
        ending.set()
        await go_on.wait()
        self.ended = True

    monkeypatch.setattr(_Box, 'cleanup', slow)
    adding = asyncio.ensure_future(_add(_uploading(launcher), _package()))
    await asyncio.wait_for(ending.wait(), 120)
    adding.cancel()
    await asyncio.sleep(0)
    assert not adding.done()
    go_on.set()
    with pytest.raises(asyncio.CancelledError):
        await adding
    assert await _versions() == [] and not node_bundle._building


@pytest.mark.asyncio
async def test_an_upload_that_gets_no_temporary_file_leaves_its_organization_free_to_upload(launcher, monkeypatch):
    def no_room(**_):
        raise OSError(28, 'No space left on device')

    monkeypatch.setattr(node_bundle.tempfile, 'mkstemp', no_room)
    with pytest.raises(OSError, match='No space left'):
        await node_bundle.build_bundle(launcher, 'org-1', 'acme__echo', _package())
    assert not node_bundle._building and launcher.boxes == []


@pytest.mark.asyncio
async def test_a_link_that_cannot_be_made_starts_no_box(launcher, monkeypatch):
    from ai.nodebox import wire

    def no_room(*_):
        raise OSError(28, 'No space left on device')

    monkeypatch.setattr(wire, 'link', no_room)
    with pytest.raises(OSError, match='No space left'):
        await node_bundle.build_bundle(launcher, 'org-1', 'acme__echo', _package())
    assert not node_bundle._building and launcher.boxes == []


@pytest.mark.full
@pytest.mark.asyncio
async def test_a_build_that_never_answers_ends_with_its_box(launcher, monkeypatch):
    monkeypatch.setattr(node_bundle, 'BUILD_SECONDS', 3)
    launcher.host = 'import time\ntime.sleep(600)'
    with pytest.raises(node_bundle.BundleUnavailable, match='took over 3 seconds'):
        await _add(_uploading(launcher), _package())
    assert await _versions() == [] and not node_bundle._building


def test_one_node_that_needs_the_whole_pipeline_takes_the_others_with_it(monkeypatch):
    light, whole = {'box': {'route': 'light'}}, {'box': {'route': 'whole'}}
    assert node_bundle.split({'a': light}, True) == ({}, {'a': light})
    assert node_bundle.split({'a': light}, False) == ({'a': light}, {})
    # A bundle made for another base image is refused by a box of this one: its node runs from its package
    monkeypatch.setattr(node_bundle, '_base', {'numpy': '2.4.0'})
    moved = {'box': {'route': 'light', 'base': {'numpy': '1.26.4'}}}
    assert node_bundle.split({'a': {'box': {'route': 'light', 'base': {'numpy': '2.4.0'}}}}, True)[1]
    assert node_bundle.split({'a': moved}, True) == ({'a': moved}, {})
    # A version published before boxes has no such field
    for other in (whole, {}):
        assert node_bundle.split({'a': light, 'b': other}, True) == ({'a': light, 'b': other}, {})
