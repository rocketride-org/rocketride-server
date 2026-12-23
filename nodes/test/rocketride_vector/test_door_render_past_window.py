# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The vector door's ``render`` reads every chunk of an object, whatever its chunkId.

The door's SQLite backend runs for real on a file. The tests are here and not with the door's own: ``ai:test``
leaves the ``doors`` folder out, ``nodes:test`` runs this one. They import no node, so no package is installed.
"""

import sqlite3

import pytest

from ai.doors.backend import Target
from ai.doors.vector import VectorBackend, encode_embedding

#: The chunkIds ``render`` once read: those below 32 Mi. A chunk at or past it was left out of the text.
FIRST_WINDOW = 32 * 1024 * 1024


@pytest.fixture
def door(tmp_path):
    """The door's backend on an empty SQLite file, with the collection ``docs``."""
    path = tmp_path / 'vector.sqlite'
    url = f'sqlite:///{path.as_posix()}'
    backend = VectorBackend(
        Target(key=str(path), kind='user', owner_id='local', org_id='local', dialect='sqlite', url=url)
    )
    backend.call('ensure', {'collection': 'docs', 'dims': 2}, None)
    yield backend
    backend.close()


def _upsert(door, *chunks):
    """Write ``(chunkId, content)`` pairs as chunks of the object ``a``."""
    rows = [
        {'objectId': 'a', 'chunkId': chunk_id, 'content': content, 'embedding': encode_embedding([1.0, 0.0])}
        for chunk_id, content in chunks
    ]
    door.call('upsert', {'collection': 'docs', 'chunks': rows}, None)


def _render(door, **args):
    body, _ = door.call('render', {'collection': 'docs', 'objectId': 'a', **args}, None)
    return body


@pytest.mark.parametrize('far', [FIRST_WINDOW, 2**63 - 1])
def test_render_includes_a_chunk_past_the_first_window(door, far):
    """A chunk past the first window is in the text and the total, and a page can start in it."""
    _upsert(door, (far, 'far'), (0, 'A'), (1, 'B'))

    whole = _render(door)
    assert (whole['text'], whole['total'], whole['next']) == ('ABfar', 5, None)

    first = _render(door, length=3)
    assert (first['text'], first['next']) == ('ABf', 3)
    last = _render(door, offset=3, length=3, version=first['version'])
    assert (last['text'], last['next']) == ('ar', None)


def test_render_text_is_unchanged_inside_the_window(door, tmp_path):
    """Chunks join in chunkId order, a repeated chunkId is its highest id's row, NULL is no text, below 0 is not read."""
    _upsert(door, (2, 'C'), (0, 'A'), (1, 'old'), (3, None), (-1, 'below'), (FIRST_WINDOW - 1, 'Z'))
    # The second row of chunk 1 is written past the door, so the test does not depend on what an upsert replaces
    raw = sqlite3.connect(tmp_path / 'vector.sqlite')
    with raw:
        raw.execute("INSERT INTO docs (objectId, chunkId, content) VALUES ('a', 1, 'B')")
    raw.close()

    whole = _render(door)
    assert (whole['text'], whole['offset'], whole['total'], whole['next']) == ('ABCZ', 0, 4, None)
    # The version counts the rows that were read: the two rows of chunk 1, and not the one below 0
    assert whole['version'].split('.')[0] == '6'
