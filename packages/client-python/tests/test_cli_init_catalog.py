# =============================================================================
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
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING
# FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER
# DEALINGS IN THE SOFTWARE.
# =============================================================================

"""
``rocketride init`` and the workspace node catalog: the list, then each node's full definition from
``get_service``, one node per request; an incomplete, refused or locked-out catalog is a degraded step.

The client is a stand-in and the downloads after the catalog succeed with placeholder bytes, so only the
catalog decides the outcome. The TypeScript twin (``packages/client-typescript/tests/cli-init-catalog.test.ts``)
holds the same cases.
"""

import argparse
import importlib
import json
import os
import urllib.error
import urllib.request

import pytest

cli_auth = importlib.import_module('rocketride.cli.commands.auth')


class _FakeClient:
    """Answers the list with digests and each node with its full definition (or an error)."""

    def __init__(self, failing=()):
        self.list_calls = []
        self.asked = []
        self.failing = set(failing)

    async def get_services(self, *args, **kwargs):
        self.list_calls.append((args, kwargs))
        return {
            'services': {
                'rocketride.ocr': {'title': 'OCR', 'classType': ['filter'], 'lanes': {}, 'sha256': 'h-ocr'},
                'rocketride.chat': {'title': 'Chat', 'classType': ['llm'], 'lanes': {}, 'sha256': 'h-chat'},
            },
            'icons': {},
            'version': 5,
        }

    async def get_service(self, name):
        self.asked.append(name)
        if name in self.failing:
            raise RuntimeError('connection lost')
        return {'title': name, 'properties': [{'name': 'language', 'path': 'language'}]}

    def is_connected(self):
        return False

    async def disconnect(self):
        return None


@pytest.fixture
def init(monkeypatch, tmp_path, capsys):
    """Run ``rocketride init`` in a workspace of its own against a stand-in client: (exit code, JSON result, lines)."""
    ws = tmp_path / 'ws'
    ws.mkdir()

    def fetch_artifact(*args, **kwargs):
        return b'placeholder'

    def install_docs_bundle(*args, **kwargs):
        return False

    monkeypatch.setattr(cli_auth, 'fetch_artifact', fetch_artifact)
    monkeypatch.setattr(cli_auth, 'install_docs_bundle', install_docs_bundle)
    monkeypatch.chdir(ws)

    async def run(client):
        async def connect_client(uri, apikey='', on_event=None):
            return client

        monkeypatch.setattr(cli_auth, 'connect_client', connect_client)
        result_path = tmp_path / 'result.json'
        args = argparse.Namespace(uri='http://127.0.0.1:9', apikey='k', json=str(result_path))
        code = await cli_auth.run_init(args)
        result = json.loads(result_path.read_text(encoding='utf-8'))
        return code, result, capsys.readouterr().out.splitlines()

    run.ws = ws
    return run


@pytest.mark.asyncio
async def test_init_writes_each_nodes_full_definition_and_reports_the_catalog(init):
    client = _FakeClient()

    code, result, _ = await init(client)

    ws = str(init.ws)
    with open(os.path.join(ws, '.rocketride', 'schema', 'rocketride.ocr.json'), 'r', encoding='utf-8') as f:
        # The definition comes from get_service, settings included
        assert json.load(f) == {'title': 'rocketride.ocr', 'properties': [{'name': 'language', 'path': 'language'}]}
    assert sorted(client.asked) == ['rocketride.chat', 'rocketride.ocr']
    # The list is asked for as is: no form that returns every definition at once
    assert client.list_calls == [((), {})]
    with open(os.path.join(ws, '.rocketride', 'services-sync.json'), 'r', encoding='utf-8') as f:
        nodes = json.load(f)['nodes']
    assert {name: (record['sha256'], record['version']) for name, record in nodes.items()} == {
        'rocketride.chat': ('h-chat', 5),
        'rocketride.ocr': ('h-ocr', 5),
    }
    assert code == 0
    assert result.get('initialized') is True
    assert 'downloads' not in result
    assert result.get('catalog') == {
        'fetched': 2,
        'kept': 0,
        'removed': 0,
        'failed': [],
        'skipped': [],
        'notRemoved': [],
    }


@pytest.mark.asyncio
async def test_a_node_that_cannot_be_fetched_makes_init_degraded_and_is_named(init):
    code, result, lines = await init(_FakeClient(failing=['rocketride.chat']))

    assert code == 1
    assert result.get('initialized') is False
    assert result.get('catalog') == {
        'fetched': 1,
        'kept': 0,
        'removed': 0,
        'failed': ['rocketride.chat'],
        'skipped': [],
        'notRemoved': [],
    }
    assert (
        'warning: the service catalog is incomplete: 1 node(s) could not be fetched (rocketride.chat); run `rocketride init` '
        'again to retry them.'
    ) in lines
    assert 'Workspace set up against http://127.0.0.1:9, but its service catalog is not complete.' in lines


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'route, file, label, warning',
    [
        (
            'client/shell',
            'shell.tgz',
            'platform package (shell.tgz)',
            'could not vendor the platform package (shell.tgz)',
        ),
        (
            'client/typescript',
            'rocketride.tgz',
            'client SDK package (rocketride.tgz)',
            'could not vendor the client SDK package (rocketride.tgz)',
        ),
        ('client/docs', 'docs.zip', 'agent docs bundle (docs.zip)', 'could not install the agent docs bundle'),
    ],
)
async def test_a_download_the_server_does_not_serve_makes_init_degraded_and_is_named(
    init, monkeypatch, route, file, label, warning
):
    # The TypeScript CLI stops at this download with an error naming it, so this case has no twin there
    provision = importlib.import_module('rocketride_common.provision')

    def urlopen(url, timeout):
        if url.endswith(route):
            raise urllib.error.HTTPError(url, 404, 'Not Found', {}, None)
        raise AssertionError(f'only {route} is fetched for real here, not {url}')

    def fetch_artifact(base, artifact_route, artifact_label, timeout=60):
        if artifact_route == route:
            return provision.fetch_artifact(base, artifact_route, artifact_label, timeout)
        return b'placeholder'

    monkeypatch.setattr(urllib.request, 'urlopen', urlopen)
    monkeypatch.setattr(cli_auth, 'fetch_artifact', fetch_artifact)
    if file == 'docs.zip':
        monkeypatch.setattr(cli_auth, 'install_docs_bundle', provision.install_docs_bundle)

    code, result, lines = await init(_FakeClient())

    reason = f'http://127.0.0.1:9 does not serve the {label} (HTTP 404)'
    assert code == 1
    assert result.get('initialized') is False
    assert result.get('downloads') == {'failed': {file: reason}}
    assert result['catalog']['failed'] == []
    assert f'warning: {warning}: {reason}' in lines
    assert 'Workspace set up against http://127.0.0.1:9, but some downloads failed.' in lines


def _make_dir_link(target, link):
    """A link to a folder: a directory symlink, else (Windows, no symlink privilege) a junction; False if neither."""
    try:
        os.symlink(target, link, target_is_directory=True)
        return True
    except OSError:
        pass
    if os.name == 'nt':
        try:
            import _winapi

            _winapi.CreateJunction(target, link)
            return True
        except (ImportError, AttributeError, OSError):
            pass
    return False


@pytest.mark.asyncio
async def test_a_linked_rocketride_folder_stops_init_before_anything_is_written(init, tmp_path):
    outside = tmp_path / 'outside'
    outside.mkdir()
    (outside / 'sentinel.txt').write_text('S', encoding='utf-8')
    link = os.path.join(str(init.ws), '.rocketride')
    if not _make_dir_link(str(outside), link):
        pytest.skip('this platform refuses both a directory symlink and a junction here')
    client = _FakeClient()

    code, result, lines = await init(client)

    message = f'{link} is a link; the service catalog is not synced through a link.'
    # Nothing appears in or changes under the folder the link points at: no download, no docs, no catalog
    assert sorted(os.listdir(str(outside))) == ['sentinel.txt']
    assert (outside / 'sentinel.txt').read_text(encoding='utf-8') == 'S'
    # Nor anywhere in the workspace
    assert sorted(os.listdir(str(init.ws))) == ['.rocketride']
    assert client.list_calls == [] and client.asked == []
    assert code == 1
    assert result.get('initialized') is False
    assert result.get('catalog') == {'refused': message}
    assert message in lines


class _SwappingClient(_FakeClient):
    """While init waits for the list, another local process turns .rocketride into a link to a folder outside."""

    def __init__(self, link, outside):
        super().__init__()
        self.link, self.outside, self.swapped = link, outside, False

    async def get_services(self, *args, **kwargs):
        self.swapped = _make_dir_link(self.outside, self.link)
        return await super().get_services(*args, **kwargs)


@pytest.mark.asyncio
async def test_a_rocketride_folder_turned_into_a_link_while_init_runs_stops_it_before_any_write(init, tmp_path):
    outside = tmp_path / 'outside'
    outside.mkdir()
    (outside / 'sentinel.txt').write_text('S', encoding='utf-8')
    link = os.path.join(str(init.ws), '.rocketride')
    client = _SwappingClient(link, str(outside))

    code, result, lines = await init(client)

    if not client.swapped:
        pytest.skip('this platform refuses both a directory symlink and a junction here')
    message = f'{link} is a link; the service catalog is not synced through a link.'
    # The sync refused the link, and init wrote nothing after it: no download, no docs, no catalog
    assert sorted(os.listdir(str(outside))) == ['sentinel.txt']
    assert (outside / 'sentinel.txt').read_text(encoding='utf-8') == 'S'
    assert client.asked == []
    assert code == 1
    assert result.get('initialized') is False
    assert result.get('catalog') == {'refused': message}
    assert message in lines


@pytest.mark.asyncio
async def test_an_older_entry_that_cannot_be_removed_makes_init_degraded_and_is_named(init, monkeypatch):
    os.makedirs(os.path.join(str(init.ws), '.rocketride', 'schema'))
    with open(os.path.join(str(init.ws), '.rocketride', 'schema', 'stale.json'), 'w', encoding='utf-8') as f:
        f.write('{}')
    real_unlink = os.unlink

    def refuse(target, *args, **kwargs):
        # The platform will not let go of it (a locked file, a permission)
        if str(target).endswith('stale.json'):
            raise PermissionError(13, 'Permission denied')
        return real_unlink(target, *args, **kwargs)

    monkeypatch.setattr(os, 'unlink', refuse)
    monkeypatch.setattr(os, 'remove', refuse)

    code, result, lines = await init(_FakeClient())

    assert code == 1
    assert result.get('initialized') is False
    assert result.get('catalog') == {
        'fetched': 2,
        'kept': 0,
        'removed': 0,
        'failed': [],
        'skipped': [],
        'notRemoved': ['stale.json'],
    }
    assert (
        'warning: the service catalog is incomplete: 1 older entr(ies) could not be removed from .rocketride/schema '
        '(stale.json); run `rocketride init` again once nothing holds them.'
    ) in lines
