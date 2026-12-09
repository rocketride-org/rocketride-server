# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Documents on an Azure store read back through the handle API with the bytes they were written with (R447).

The Azure provider is driven against a fake blob that keeps what is uploaded and serves it back, so the bytes a write
stores and the bytes a read returns are what the real service would hold. Each blob is one object: ``upload_blob``
replaces it (or refuses when ``overwrite=False`` finds one), ``download_blob`` returns it whole or a range of it, and
``get_blob_properties`` reports its size.
"""

from __future__ import annotations

import json
import sys
from types import SimpleNamespace
from typing import Dict
from unittest.mock import MagicMock, Mock

import pytest

from ai.account.models import RequestContext
from ai.account.store import Store


class _Exists(Exception):
    """The fake service's answer to an upload with ``overwrite=False`` onto an existing blob."""


class _Blob:
    """One blob of the fake service, kept in the account's dict by name."""

    def __init__(self, blobs: Dict[str, bytes], name: str) -> None:
        self._blobs, self._name = blobs, name

    def upload_blob(self, data, overwrite=True, **kwargs):
        if not overwrite and self._name in self._blobs:
            raise _Exists(self._name)
        self._blobs[self._name] = bytes(data.encode('utf-8') if isinstance(data, str) else data)
        return {'etag': '"1"', 'last_modified': None}

    def download_blob(self, offset=None, length=None, **kwargs):
        if self._name not in self._blobs:
            raise FileNotFoundError(self._name)
        data = self._blobs[self._name]
        if offset is not None:
            data = data[offset : offset + length if length is not None else None]
        return SimpleNamespace(readall=lambda: data)

    def get_blob_properties(self, **kwargs):
        if self._name not in self._blobs:
            raise FileNotFoundError(self._name)
        return SimpleNamespace(size=len(self._blobs[self._name]), etag='"1"', last_modified=None)


@pytest.fixture
def blobs(monkeypatch) -> Dict[str, bytes]:
    """The fake Azure account's blobs by name, with the SDK modules stood in."""
    held: Dict[str, bytes] = {}
    storage, core = MagicMock(), MagicMock()
    core.exceptions.ResourceExistsError = _Exists
    monkeypatch.setitem(sys.modules, 'azure', MagicMock())
    monkeypatch.setitem(sys.modules, 'azure.storage', MagicMock())
    monkeypatch.setitem(sys.modules, 'azure.storage.blob', storage)
    monkeypatch.setitem(sys.modules, 'azure.core', core)
    monkeypatch.setitem(sys.modules, 'azure.core.credentials', core.credentials)
    monkeypatch.setitem(sys.modules, 'azure.core.exceptions', core.exceptions)
    service = Mock()
    service.get_blob_client.side_effect = lambda container, blob: _Blob(held, blob)
    storage.BlobServiceClient.from_connection_string.return_value = service
    return held


def _file_store():
    """An internal FileStore over a fresh AzureBlobStore (container c, prefix p)."""
    from ai.account.store_providers.azure import AzureBlobStore

    backend = AzureBlobStore('azureblob://c/p', '{"connection_string":"DefaultEndpointsProtocol=https;AccountName=t"}')
    store = Store(backend)
    return store._file_store(RequestContext.internal('test'), client_id='u')


#: A document holding text outside ASCII and outside Latin-1.
DOCUMENT = {'name': 'Café Zürich', 'note': 'naïve – “quoted” – 日本 – 😀'}


@pytest.mark.asyncio
async def test_put_json_round_trips_non_ascii_text(blobs):
    fs = _file_store()

    await fs.put_json('doc.json', DOCUMENT)

    assert await fs.get_json('doc.json') == DOCUMENT
    (stored,) = blobs.values()
    assert json.loads(stored.decode('utf-8')) == DOCUMENT


@pytest.mark.asyncio
async def test_create_json_round_trips_non_ascii_text(blobs):
    fs = _file_store()

    assert await fs.create_json('new.json', DOCUMENT) is True

    assert await fs.get_json('new.json') == DOCUMENT


@pytest.mark.asyncio
async def test_put_json_stores_its_payload_as_given(blobs):
    """put_json goes through write_object: the stored bytes are the payload, never re-encoded as text (R447)."""
    fs = _file_store()

    written = await fs.put_json('doc.json', DOCUMENT)

    (stored,) = blobs.values()
    assert len(stored) == written
    assert stored == json.dumps(DOCUMENT, indent=2).encode('utf-8')


@pytest.mark.asyncio
async def test_the_app_build_log_reads_back_through_the_handle_api_unchanged(blobs, monkeypatch):
    """The build log holds raw UTF-8 (a build prints ✓ and …), and the build_log verb reads it with open_read (R447).

    Written through the base write_bytes, Azure stored it re-encoded and the handle API read it back garbled.
    """
    from ai.account.app_build import AppBuildWorker
    from ai.account.store_providers.azure import AzureBlobStore

    backend = AzureBlobStore('azureblob://c/p', '{"connection_string":"DefaultEndpointsProtocol=https;AccountName=t"}')
    store = Store(backend)
    monkeypatch.setattr(Store, 'instance', classmethod(lambda cls: store))
    log = 'vite v6 building for production…\n✓ 42 modules transformed – café 日本'

    await AppBuildWorker._write_log(None, 'apps/a1/v000001', [log])

    (stored,) = blobs.values()
    assert stored == log.encode('utf-8')
    handle = await backend.open_read('apps/a1/v000001/build.log')
    assert (await backend.read_chunk('apps/a1/v000001/build.log', handle['context'], 0, len(stored))).decode(
        'utf-8'
    ) == log
