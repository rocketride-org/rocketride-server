# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The vector door's ``list`` operation, paged by cursor and by path prefix, on its SQLite backend.

It is here and not with the door's own tests: ``ai:test`` leaves the ``doors`` folder out, ``nodes:test`` runs
this one. It drives the door alone, on a file under ``tmp_path``, and imports no node.
"""

import json

import pytest

from ai.doors.backend import Target
from ai.doors.vector import VectorBackend, encode_embedding


@pytest.fixture
def door(tmp_path):
    """The door on an empty collection ``docs``."""
    path = tmp_path / 'vector.sqlite'
    backend = VectorBackend(
        Target(
            key=str(path),
            kind='user',
            owner_id='local',
            org_id='local',
            dialect='sqlite',
            url=f'sqlite:///{path.as_posix()}',
        )
    )
    backend.call('ensure', {'collection': 'docs', 'dims': 2}, None)
    yield backend
    backend.close()


def _put(door, **parents):
    """Store one active object per name, each under the parent given."""
    chunks = [
        {'objectId': name, 'chunkId': 0, 'content': name, 'parent': parent, 'embedding': encode_embedding([1.0, 0.0])}
        for name, parent in parents.items()
    ]
    door.call('upsert', {'collection': 'docs', 'chunks': chunks}, None)


def _list(door, **args):
    body, _ = door.call('list', {'collection': 'docs', **args}, None)
    return [item['objectId'] for item in body['items']], body['total']


def test_list_after_skips_nothing_when_an_object_is_added_before_the_cursor(door):
    _put(door, **{f'doc{i}': '/p' for i in range(1, 6)})
    assert _list(door, limit=2) == (['doc1', 'doc2'], 5)

    _put(door, doc0='/p')

    # The offset walk hands doc2 out a second time; the cursor goes on where the page ended.
    assert _list(door, limit=2, offset=2) == (['doc2', 'doc3'], 6)
    assert _list(door, limit=2, after='doc2') == (['doc3', 'doc4'], 6)
    assert _list(door, limit=2, after='doc4') == (['doc5'], 6)


def test_list_path_prefix_matches_percent_underscore_and_case_literally(door):
    _put(door, a='a_b%/x', b='aXb1/x', c='A_b%/x', d='a_b%/y', e='x/a_b%/x')

    assert _list(door, pathPrefix='a_b%') == (['a', 'd'], 2)
    assert _list(door, pathPrefix='a_b%', after='a') == (['d'], 2)
    assert _list(door, pathPrefix='a_b%', parent='a_b%/y') == (['d'], 1)


def test_list_path_prefix_stops_at_a_folder_only_with_its_separator(door):
    _put(door, a='docs/sub/x', b='docs/subway/x', c='docs/sub.txt')

    assert _list(door, pathPrefix='docs/sub') == (['a', 'b', 'c'], 3)
    assert _list(door, pathPrefix='docs/sub/') == (['a'], 1)


def test_list_pages_through_paths_and_ids_that_hold_a_nul(door):
    """SQLite stores a NUL in text, so an id a page ends on is a cursor, and a path is matched past it."""
    _put(door, **{'a\0a': 'p\0q/x', 'a\0b': 'p\0q/y', 'b': 'p\0r', 'c': 'p'})

    assert _list(door, pathPrefix='p\0q') == (['a\0a', 'a\0b'], 2)
    assert _list(door, pathPrefix='p\0') == (['a\0a', 'a\0b', 'b'], 3)
    assert _list(door, pathPrefix='p\0q', after='a\0a') == (['a\0b'], 2)


def test_list_takes_an_empty_after_as_not_given(door):
    _put(door, a='/p', b='/p')

    assert _list(door, after='', offset=1) == (['b'], 2)


def test_list_with_an_empty_prefix_keeps_an_object_that_has_no_parent(door):
    _put(door, a='/x', b=None)

    assert _list(door, pathPrefix='') == (['a', 'b'], 2)
    assert _list(door, pathPrefix='/') == (['a'], 1)


@pytest.mark.parametrize(
    'args, message',
    [
        ({'after': 'a', 'offset': 1}, 'after or offset, not both'),
        ({'after': 5}, 'after must be a string'),
        ({'pathPrefix': 5}, 'pathPrefix must be a string'),
    ],
    ids=['after-with-offset', 'after-type', 'prefix-type'],
)
def test_list_refuses_a_page_it_cannot_serve(door, args, message):
    with pytest.raises(ValueError, match=message):
        _list(door, **args)


def _client(monkeypatch, door, ignored=()):
    """The nodes' door client on this door; ``ignored`` are the arguments a server from before them does not read."""
    from rocketlib import doors

    def request(command, arguments, data):
        if command == 'door.open':
            return {'handle': 'h', 'dialect': 'sqlite', 'inTransaction': False}, None
        sent = json.loads(json.dumps(arguments))
        unread = ('handle', 'correlationId', *ignored)
        return door.call(command.split('.')[1], {k: v for k, v in sent.items() if k not in unread}, None)

    monkeypatch.setattr(doors, '_channel', request)
    return doors.NodeVector('binding')


PAGINGS = [{'after': 'b'}, {'path_prefix': '/a'}, {'after': 'a', 'path_prefix': '/b'}]


@pytest.mark.parametrize('paging', PAGINGS, ids=['after', 'prefix', 'both'])
@pytest.mark.parametrize('collection', ['docs', 'absent'])
def test_a_server_from_before_the_cursor_and_the_prefix_is_refused(monkeypatch, door, paging, collection):
    """It would answer every page with the first one, and any prefix with every document."""
    from rocketlib import DoorRefused

    _put(door, a='/a', b='/b', c='/c')
    client = _client(monkeypatch, door, ignored=('after', 'pathPrefix'))

    with pytest.raises(DoorRefused, match='too old for after and path_prefix; update the server'):
        client.list(collection, **paging)
    # What it can do it still does
    assert client.list('docs', offset=1, after='', path_prefix='')['total'] == 3


@pytest.mark.parametrize('paging, names', zip(PAGINGS, (['c'], ['a'], ['b'])), ids=['after', 'prefix', 'both'])
def test_a_server_that_reads_them_is_not_refused(monkeypatch, door, paging, names):
    _put(door, a='/a', b='/b', c='/c')
    client = _client(monkeypatch, door)

    assert [item['objectId'] for item in client.list('docs', **paging)['items']] == names
    assert client.list('absent', **paging)['items'] == []
