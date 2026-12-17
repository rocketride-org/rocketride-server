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

"""
``rocketride init`` writes each node's full definition into the workspace: the list, then one node at a time.

The client is a stand-in; the downloads after the catalog fail on purpose (no server), which init reports as
degraded and survives.
"""

import argparse
import importlib
import json
import os

import pytest

cli_auth = importlib.import_module('rocketride.cli.commands.auth')


class _FakeClient:
    """Answers the list with digests and each node with its full definition."""

    def __init__(self):
        self.list_calls = []
        self.asked = []

    async def get_services(self, *args, **kwargs):
        self.list_calls.append((args, kwargs))
        return {
            'services': {'ocr': {'title': 'OCR', 'classType': ['filter'], 'lanes': {}, 'sha256': 'h-ocr'}},
            'icons': {},
            'version': 5,
        }

    async def get_service(self, name):
        self.asked.append(name)
        return {'title': 'OCR', 'properties': [{'name': 'language', 'path': 'language'}]}

    def is_connected(self):
        return False

    async def disconnect(self):
        return None


@pytest.mark.asyncio
async def test_init_writes_each_nodes_full_definition_from_get_service(monkeypatch, tmp_path):
    client = _FakeClient()

    async def connect_client(uri, apikey='', on_event=None):
        return client

    def no_download(*args, **kwargs):
        raise RuntimeError('no server in this test')

    monkeypatch.setattr(cli_auth, 'connect_client', connect_client)
    monkeypatch.setattr(cli_auth, 'fetch_artifact', no_download)
    monkeypatch.setattr(cli_auth, 'install_docs_bundle', no_download)
    monkeypatch.chdir(tmp_path)
    args = argparse.Namespace(uri='http://127.0.0.1:9', apikey='k', json=None)

    await cli_auth.run_init(args)

    with open(os.path.join(tmp_path, '.rocketride', 'schema', 'ocr.json'), 'r', encoding='utf-8') as f:
        schema = json.load(f)
    # The definition comes from get_service, settings included; the list call takes no options
    assert schema == {'title': 'OCR', 'properties': [{'name': 'language', 'path': 'language'}]}
    assert client.asked == ['ocr']
    assert client.list_calls == [((), {})]
    record_path = os.path.join(tmp_path, '.rocketride', 'services-sync.json')
    assert os.path.exists(record_path)
    with open(record_path, 'r', encoding='utf-8') as f:
        assert json.load(f) == {'version': 5, 'nodes': {'ocr': {'sha256': 'h-ocr'}}}
