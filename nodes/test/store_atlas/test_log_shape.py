# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The Atlas store's log lines carry counts, field names and types, never the caller's data.

The node's own Store runs; only pymongo is stood in (while atlas.py loads) and
the collection is a mock, so no MongoDB server is needed. Each test puts a
sentinel string in the documents, metadata or error message and checks that
no captured log line contains it.

Usage:
    python -m pytest nodes/test/store_atlas/test_log_shape.py -v
"""

import importlib.util
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

SENTINEL = 'SECRET-CALLER-DATA-7f3a'

# pymongo is stubbed only while atlas.py runs, as in test_isdeleted_filter:
# afterwards sys.modules holds what it held before. pydantic stays real, since
# the metadata tests need its ValidationError.
_PYMONGO_MODULES = (
    'pymongo',
    'pymongo.collection',
    'pymongo.database',
    'pymongo.errors',
    'pymongo.operations',
)
_saved_modules = {name: sys.modules.get(name) for name in _PYMONGO_MODULES}
for _name in _PYMONGO_MODULES:
    sys.modules[_name] = MagicMock()
try:
    _atlas_path = Path(__file__).parent.parent.parent / 'src' / 'nodes' / 'store_atlas' / 'atlas.py'
    _spec = importlib.util.spec_from_file_location('_atlas_log_shape', _atlas_path)
    atlas_mod = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(atlas_mod)
finally:
    for _name, _module in _saved_modules.items():
        if _module is None:
            sys.modules.pop(_name, None)
        else:
            sys.modules[_name] = _module


class _DocFilter:
    """The DocFilter fields searchSemantic and _convertFilter read."""

    nodeId = None
    isTable = None
    tableIds = None
    parent = None
    parents = None
    permissions = None
    objectIds = None
    isDeleted = None
    chunkIds = None
    minChunkId = None
    maxChunkId = None
    limit = 25
    offset = 0


class _OperationFailure(Exception):
    """A real exception class standing in for pymongo's, with the code pymongo's carries."""

    def __init__(self, message: str, code: int):
        """Keep the server's message and code."""
        super().__init__(message)
        self.code = code


@pytest.fixture
def store():
    """Create a Store on a mock client whose collection is a mock."""
    config = {'database': 'testdb', 'collection': 'testcol', 'score': 0.5}
    client = MagicMock()
    s = atlas_mod.Store('mongodb', config, {}, client)
    s.collection = MagicMock()
    s.database = MagicMock()
    s.doesCollectionExist = lambda *_a, **_kw: True
    return s


@pytest.fixture
def logs():
    """Capture every debug, warning and error line atlas.py writes."""
    lines = []

    def capture(message, *_args, **_kwargs):
        lines.append(str(message))

    with (
        patch.object(atlas_mod, 'debug', capture),
        patch.object(atlas_mod, 'warning', capture),
        patch.object(atlas_mod, 'error', capture),
    ):
        yield lines


def _row(chunk: int) -> dict:
    """One stored document whose content, metadata and embedding all carry the sentinel."""
    return {
        '_id': f'id-{chunk}',
        'content': f'{SENTINEL} page text {chunk}',
        'embedding': [0.25, 0.5],
        'score': 0.9,
        'meta': {'objectId': 'obj', 'chunkId': chunk, 'parent': f'/{SENTINEL}.pdf', 'note': SENTINEL},
    }


def test_semantic_search_logs_the_count_never_the_results(store, logs):
    """The results line is a count; the content, metadata and embeddings never reach the log."""
    query = MagicMock(embedding=[0.1, 0.2], embedding_model='model')
    store.collection.aggregate.return_value = iter([_row(0), _row(1)])

    with patch.object(atlas_mod, 'OperationFailure', _OperationFailure):
        docs = store.searchSemantic(query, _DocFilter())

    assert len(docs) == 2
    assert not [line for line in logs if SENTINEL in line]
    assert any('2 result' in line for line in logs)


def test_a_failed_search_logs_the_code_never_the_message(store, logs):
    """The server's message can echo a filter value; the log keeps the code and the raise keeps the message."""
    query = MagicMock(embedding=[0.1, 0.2], embedding_model='model')
    store.collection.aggregate.side_effect = _OperationFailure(f'Regular expression is invalid: {SENTINEL}(', 51091)

    with patch.object(atlas_mod, 'OperationFailure', _OperationFailure):
        with pytest.raises(_OperationFailure, match=SENTINEL):
            store.searchSemantic(query, _DocFilter())

    assert not [line for line in logs if SENTINEL in line]
    assert any('51091' in line for line in logs)


def test_a_metadata_value_that_will_not_convert_is_not_logged(store, logs):
    """A stored value that is not an int is named by field and type, never quoted."""
    metadata = store._validateMetadata({'objectId': 'obj', 'chunkId': 0, 'permissionId': SENTINEL})

    assert metadata is not None and metadata.permissionId == 0
    assert not [line for line in logs if SENTINEL in line]
    assert any('permissionId' in line and 'str' in line for line in logs)


def test_metadata_that_fails_validation_is_not_logged(store, logs):
    """A rejected metadata field is named with its error kind, never its input value."""
    metadata = store._validateMetadata({'objectId': 'obj', 'chunkId': SENTINEL})

    assert metadata is None
    assert not [line for line in logs if SENTINEL in line]
    assert any('chunkId' in line and '1 invalid field' in line for line in logs)
