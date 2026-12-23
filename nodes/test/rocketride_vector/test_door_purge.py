# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The vector door's ``purge`` on its SQLite backend.

It is here for the reason test_door_reingest.py gives: ``nodes:test`` runs this folder, ``ai:test`` leaves the
door's own tests out. It drives the door alone, on a file under ``tmp_path``, and imports no node.
"""

import pytest

from ai.doors.backend import Target
from ai.doors.vector import VectorBackend, encode_embedding


@pytest.fixture
def door(tmp_path):
    """Calls on a door with an empty collection ``docs``."""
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
    yield call
    backend.close()


def _write(door, object_id, chunk_ids):
    chunk = {'objectId': object_id, 'content': 'text', 'embedding': encode_embedding([1.0, 0.0])}
    door('upsert', chunks=[{**chunk, 'chunkId': i} for i in chunk_ids])


def _trash(door, *object_ids):
    door('set_deleted', objectIds=list(object_ids), deleted=True)


def _listed(door, deleted):
    return {item['objectId']: item['chunks'] for item in door('list', deleted=deleted)['items']}


def test_purge_removes_only_the_trash_and_names_what_is_still_stored(door):
    for object_id in ('restored', 'trashed', 'live', 'other'):
        _write(door, object_id, [0, 1])
    _trash(door, 'restored', 'trashed', 'other')
    door('set_deleted', objectIds=['restored'], deleted=False)

    answer = door('purge', objectIds=['restored', 'trashed', 'live', 'never-stored'])

    assert (answer['deleted'], sorted(answer['kept'])) == (2, ['live', 'restored'])
    assert (_listed(door, False), _listed(door, True)) == ({'live': 2, 'restored': 2}, {'other': 2})


def test_purge_takes_the_trashed_chunks_of_a_document_that_is_also_live(door):
    _write(door, 'a', [0, 1, 2])
    _trash(door, 'a')
    _write(door, 'a', [1])

    assert door('purge', objectIds=['a']) == {'deleted': 2, 'kept': ['a']}
    assert (_listed(door, False), _listed(door, True)) == ({'a': 1}, {})


def test_purge_tells_apart_ids_that_differ_by_a_space(door):
    names = ['x', 'x ', ' x', ' ']
    for name in names:
        _write(door, name, [0])
    _trash(door, *names)

    assert door('purge', objectIds=['x ']) == {'deleted': 1, 'kept': []}
    assert _listed(door, True) == {'x': 1, ' x': 1, ' ': 1}
    assert door('purge', objectIds=[' ']) == {'deleted': 1, 'kept': []}
    assert _listed(door, True) == {'x': 1, ' x': 1}


@pytest.mark.parametrize('object_ids', [['a', ''], ['a', 7], ['a', None], 'a', None])
def test_purge_refuses_an_id_that_is_empty_or_not_a_string_and_removes_nothing(door, object_ids):
    _write(door, 'a', [0])
    _trash(door, 'a')

    with pytest.raises(ValueError):
        door('purge', objectIds=object_ids)
    assert _listed(door, True) == {'a': 1}
