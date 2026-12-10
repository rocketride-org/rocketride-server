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

    def exists(self, **kwargs):
        return self._name in self._blobs

    def download_blob(self, offset=None, length=None, **kwargs):
        if self._name not in self._blobs:
            # Worded as the service's answer, which the store reads as not found
            raise FileNotFoundError(f'BlobNotFound: {self._name}')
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
    # The transport errors the store retries are classes, as the SDK's are, so its except clauses can name them
    core.exceptions.ServiceRequestError = type('ServiceRequestError', (Exception,), {})
    core.exceptions.ServiceResponseError = type('ServiceResponseError', (Exception,), {})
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


#: Every byte value, four times over: not UTF-8, and above Latin-1's ASCII half.
BYTES = bytes(range(256)) * 4

#: Text outside ASCII and outside Latin-1.
TEXT = 'Café – “quoted” – 日本 – 😀'


def _backend():
    """A fresh AzureBlobStore over the fake account (container c, prefix p)."""
    from ai.account.store_providers.azure import AzureBlobStore

    return AzureBlobStore('azureblob://c/p', '{"connection_string":"DefaultEndpointsProtocol=https;AccountName=t"}')


async def _handle_write(backend, name: str, data: bytes) -> None:
    """Write ``data`` through the handle API in one chunk."""
    handle = await backend.open_write(name)
    await backend.write_chunk(name, handle['context'], data)
    await backend.close_write(name, handle['context'])


async def _version_write(backend, name: str, data: bytes) -> None:
    """Replace a blob written before, at the version it has."""
    await backend.write_object(name, b'before')
    await backend.write_object_if_version(name, data, '1')


#: Each way bytes are written to the store
BYTE_WRITES = {
    'write_bytes': lambda backend, name, data: backend.write_bytes(name, data),
    'write_object': lambda backend, name, data: backend.write_object(name, data),
    'write_bytes_if_absent': lambda backend, name, data: backend.write_bytes_if_absent(name, data),
    'write_object_if_version': _version_write,
    'handle': _handle_write,
}


async def _through_the_handle(backend, name: str) -> bytes:
    """What the handle API (a download, the build log verb) reads back."""
    handle = await backend.open_read(name)
    return await backend.read_chunk(name, handle['context'], 0, handle['size'])


@pytest.mark.asyncio
@pytest.mark.parametrize('write', list(BYTE_WRITES))
async def test_bytes_written_any_way_are_stored_and_read_back_as_given(blobs, write):
    """Whatever path writes the bytes, the blob holds them as given, and read_bytes and the handle API return them.

    The base write_bytes went through text and this store uploaded it as
    UTF-8, so every byte above 0x7F was stored as two; the base read_bytes
    decoded the blob as UTF-8 first, so bytes that are not UTF-8 could not be
    read with it at all.
    """
    backend = _backend()

    await BYTE_WRITES[write](backend, 'f.bin', BYTES)

    assert blobs['p/f.bin'] == BYTES
    assert await backend.read_bytes('f.bin') == BYTES
    assert await _through_the_handle(backend, 'f.bin') == BYTES


#: Each way text is written to the store
TEXT_WRITES = {
    'write_file': lambda backend, name, text: backend.write_file(name, text),
    'write_file_atomic': lambda backend, name, text: backend.write_file_atomic(name, text),
}


@pytest.mark.asyncio
@pytest.mark.parametrize('write', list(TEXT_WRITES))
async def test_text_written_any_way_is_stored_as_utf8_and_read_back_by_every_reader(blobs, write):
    """Text is stored as its UTF-8, read_file returns the text, and read_bytes and the handle API return the UTF-8.

    The base read_bytes encoded what read_file returned as Latin-1, which
    fails on text outside Latin-1.
    """
    backend = _backend()

    await TEXT_WRITES[write](backend, 'f.txt', TEXT)

    assert blobs['p/f.txt'] == TEXT.encode('utf-8')
    assert await backend.read_file('f.txt') == TEXT
    assert await backend.read_bytes('f.txt') == TEXT.encode('utf-8')
    assert await _through_the_handle(backend, 'f.txt') == TEXT.encode('utf-8')


@pytest.mark.asyncio
async def test_a_blob_an_earlier_version_wrote_through_text_reads_back_as_stored_not_as_first_given(blobs):
    """An earlier write_bytes stored each byte above 0x7F as two; read_bytes now returns those stored bytes.

    A decision, not an accident: no deployment keeps its store on Azure, so
    no conversion is written, and such a blob has to be written again. The
    read returns what is stored, never a guess at what was meant.
    """
    given = bytes(range(256))
    blobs['p/old.bin'] = given.decode('latin-1').encode('utf-8')  # how the old write_bytes stored it

    stored = await _backend().read_bytes('old.bin')

    assert stored == blobs['p/old.bin']
    assert stored != given
    assert len(stored) == 128 + 2 * 128


@pytest.mark.asyncio
async def test_read_bytes_of_a_missing_blob_is_not_found(blobs):
    """A missing blob is StorageNotFoundError from read_bytes, as from read_file."""
    from ai.account.store import StorageNotFoundError

    with pytest.raises(StorageNotFoundError):
        await _backend().read_bytes('missing.bin')
