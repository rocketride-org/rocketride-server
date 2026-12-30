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

"""Regression tests for R09-C07-05-b1: streaming digest, icon size cap, and off-loop requirement extraction."""

from __future__ import annotations

import io
import json
import zipfile
from unittest.mock import AsyncMock, MagicMock

import pytest

from ai.account import node_deploy
from ai.account.node_deploy import MAX_ICON_BYTES, inspect_package, write_requirement_files
from ai.common.node_packages import NodePackageInvalid, content_digest, node_files, pack, zip_content_digest


def _minimal_node_files(name: str = 'demo', icon_svg: str = '<svg/>') -> dict[str, bytes]:
    module = f'acme__{name}'
    services = {
        'title': 'Demo',
        'version': '1.0.0',
        'protocol': f'acme.{name}://',
        'classType': ['text'],
        'capabilities': ['experimental'],
        'register': 'filter',
        'node': 'python',
        'path': f'nodes.{module}',
        'prefix': name,
        'description': ['Demo'],
        'icon': 'icon.svg',
        'lanes': {'answers': ['answers']},
        'propertyDefinitions': {},
        'properties': [],
    }
    return {
        '.rrnode': json.dumps({'contract': 2}).encode('utf-8'),
        'services.json': json.dumps(services).encode('utf-8'),
        '__init__.py': b'',
        'IInstance.py': b'class IInstance:\n    pass\n',
        'icon.svg': icon_svg.encode('utf-8'),
    }


def test_zip_content_digest_matches_content_digest():
    """Streaming zip_content_digest produces the exact same SHA-256 as content_digest(node_files(...))."""
    files = {
        'a.txt': b'hello' * 20000,
        'sub/b.bin': bytes(range(256)) * 500,
        'requirements.txt': b'requests>=2.0\n',
    }
    raw = pack('acme__demo', files)
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        assert zip_content_digest(zf, 'acme__demo') == content_digest(node_files(zf, 'acme__demo'))


def test_inspect_package_rejects_oversized_icon_before_xml_parse(monkeypatch):
    """An icon over MAX_ICON_BYTES is rejected before ElementTree parses it."""
    big_svg = '<svg>' + ('a' * (MAX_ICON_BYTES + 1)) + '</svg>'
    raw = pack('acme__demo', _minimal_node_files('demo', icon_svg=big_svg))

    def _must_not_parse(*_args, **_kwargs):
        raise AssertionError('ElementTree.fromstring must not run on an oversized icon')

    monkeypatch.setattr(node_deploy.ElementTree, 'fromstring', _must_not_parse)

    with pytest.raises(NodePackageInvalid, match='256 KiB limit'):
        inspect_package(raw, 'acme')


def test_inspect_package_rejects_oversized_definitions_before_parsing_them(monkeypatch):
    """The parser that takes comments is slow: together the definitions have a limit."""
    files = _minimal_node_files('demo')
    files['services.more.json'] = b'{}' + b' ' * node_deploy.MAX_DEFINITION_BYTES
    monkeypatch.setattr(node_deploy.json5, 'loads', lambda text: pytest.fail('parsed'))
    with pytest.raises(NodePackageInvalid, match='128 KiB limit'):
        inspect_package(pack('acme__demo', files), 'acme')


@pytest.mark.asyncio
async def test_write_requirement_files_only_reads_requirement_entries_off_loop(monkeypatch):
    """write_requirement_files reads only requirement/override entries and runs extraction via asyncio.to_thread."""
    files = {
        **_minimal_node_files('demo'),
        'requirements.txt': b'httpx==0.27.0\n',
        'overrides.txt': b'urllib3<3\n',
        'data/big.bin': b'X' * 1024,
    }
    raw = pack('acme__demo', files)

    read_names: list[str] = []
    orig_read = zipfile.ZipFile.read

    def _spy_read(self, name, pwd=None):
        read_names.append(name.filename if isinstance(name, zipfile.ZipInfo) else name)
        return orig_read(self, name, pwd)

    monkeypatch.setattr(zipfile.ZipFile, 'read', _spy_read)

    to_thread_calls = 0
    orig_to_thread = node_deploy.asyncio.to_thread

    async def _spy_to_thread(fn, *args, **kwargs):
        nonlocal to_thread_calls
        to_thread_calls += 1
        return await orig_to_thread(fn, *args, **kwargs)

    monkeypatch.setattr(node_deploy.asyncio, 'to_thread', _spy_to_thread)

    written: dict[str, bytes] = {}
    fake_store = MagicMock()
    fake_store.write_bytes = AsyncMock(side_effect=lambda path, data: written.__setitem__(path, data))
    fake_instance = MagicMock(_store=fake_store)

    import ai.account.store as store_mod

    monkeypatch.setattr(store_mod.Store, 'instance', staticmethod(lambda: fake_instance))

    entry = {'artifactPath': 'orgs/org-1/files/.deployments/nodes/acme.demo/v000001.json'}
    await write_requirement_files(entry, 'acme__demo', raw)

    assert to_thread_calls == 1
    assert set(read_names) == {'acme__demo/requirements.txt', 'acme__demo/overrides.txt'}
    assert written == {
        'orgs/org-1/files/.deployments/nodes/acme.demo/v000001/dist/overrides.txt': b'urllib3<3\n',
        'orgs/org-1/files/.deployments/nodes/acme.demo/v000001/dist/requirements.txt': b'httpx==0.27.0\n',
    }
