# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The vector door's ``upsert`` over an object in the trash, on its SQLite backend.

It is here and not with the door's own tests: ``ai:test`` leaves the ``doors`` folder out, ``nodes:test`` runs
this one. It drives the door alone, on a file under ``tmp_path``, and imports no node.
"""

import pytest

from ai.doors.backend import Target
from ai.doors.vector import VectorBackend, encode_embedding


@pytest.fixture
def door(tmp_path):
    """Calls on a door whose collection ``docs`` holds ``a`` (three chunks, in the trash) and ``b`` (one, live)."""
    path = tmp_path / 'vector.sqlite'
    target = Target(
        key=str(path),
        kind='user',
        owner_id='local',
        org_id='local',
        dialect='sqlite',
        url=f'sqlite:///{path.as_posix()}',
    )
    backend = VectorBackend(target)

    def call(op, **args):
        return backend.call(op, {'collection': 'docs', **args}, None)[0]

    call('ensure', dims=2)
    call('upsert', chunks=_chunks('a', [0, 1, 2]) + _chunks('b', [0]))
    call('set_deleted', objectIds=['a'], deleted=True)
    yield call
    backend.close()


def _chunks(object_id, chunk_ids, content='original'):
    return [
        {'objectId': object_id, 'chunkId': i, 'content': content, 'embedding': encode_embedding([1.0, 0.0])}
        for i in chunk_ids
    ]


def _listed(door, deleted):
    return {item['objectId']: item['chunks'] for item in door('list', deleted=deleted)['items']}


def test_reingest_of_a_trashed_object_is_live_and_the_answer_names_it(door):
    again = _chunks('b', [0], 'again') + _chunks('a', [0, 1], 'again')

    assert door('upsert', chunks=again) == {'written': 3, 'wasTrashed': ['a']}

    assert (_listed(door, False), _listed(door, True)) == ({'a': 2, 'b': 1}, {})
    assert {row['content'] for row in door('get')['rows']} == {'again'}
    # Out of the trash now, so the next write has nothing to report.
    assert door('upsert', chunks=again) == {'written': 3, 'wasTrashed': []}


def test_every_answer_carries_the_report_so_a_caller_can_tell_a_door_that_does_not_check(door):
    assert door('upsert', chunks=_chunks('c', [0])) == {'written': 1, 'wasTrashed': []}
    assert door('upsert', chunks=[]) == {'written': 0, 'wasTrashed': []}


def test_a_chunk_added_to_a_trashed_object_is_live_and_leaves_the_others_in_the_trash(door):
    assert door('upsert', chunks=_chunks('a', [1], 'again')) == {'written': 1, 'wasTrashed': ['a']}

    assert (_listed(door, False), _listed(door, True)) == ({'a': 1, 'b': 1}, {'a': 2})
