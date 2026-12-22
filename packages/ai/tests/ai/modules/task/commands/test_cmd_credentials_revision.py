# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Two people editing one connection: the second save does not overwrite the first unseen.

Every row the commands answer carries the keyring's revision of it. An update that carries the revision its editor
loaded is refused when the row has been written since, inside the keyring's own write, naming ``revision``; one that
carries none is the last write that wins.
"""

import pytest

from ai.credentials.credentials_file import FileKeyringBackend
from ai.credentials.keyring import keyring_backend, set_keyring_backend
from ai.modules.task.types import TaskError

from .test_cmd_credentials import _call, _conn, _create_args, served_scope_settings  # noqa: F401 - the fixture applies

STALE = 'This connection was changed by someone else since it was opened: reload it and make the change again'


@pytest.fixture
def file_keyring(tmp_path):
    """The open-source file keyring, registered for the test."""
    ring = FileKeyringBackend(str(tmp_path / 'credentials.json'))
    before = keyring_backend()
    set_keyring_backend(ring)
    yield ring
    set_keyring_backend(before)


async def _created(conn) -> dict:
    created = await _call(conn, 'create', **_create_args())
    listed = await _call(conn, 'list')
    return next(row for row in listed['credentials'] if row['id'] == created['id'])


@pytest.mark.asyncio
async def test_every_row_answered_carries_its_revision(file_keyring):
    conn = _conn()
    created = await _call(conn, 'create', **_create_args())
    listed = await _call(conn, 'list')
    row = next(row for row in listed['credentials'] if row['id'] == created['id'])
    got = await _call(conn, 'get', credentialId=created['id'])

    assert created.get('revision') == '0' and row.get('revision') == '0'
    assert (got.get('credential') or got).get('revision') == '0'


@pytest.mark.asyncio
async def test_an_update_answers_the_revision_it_wrote(file_keyring):
    conn = _conn()
    row = await _created(conn)

    updated = await _call(conn, 'update', credentialId=row['id'], scopes={'collection': ['docs']}, revision='0')

    assert updated.get('revision') == '1'


@pytest.mark.asyncio
async def test_a_save_from_an_editor_that_loaded_an_older_revision_is_refused_and_writes_nothing(file_keyring):
    alice, bob = _conn(), _conn()
    row = await _created(alice)
    # Both open the connection at revision 0; Alice saves first
    await _call(alice, 'update', credentialId=row['id'], scopes={'collection': ['docs']}, revision='0')

    outcome = None
    try:
        await _call(bob, 'update', credentialId=row['id'], scopes={'collection': ['logs']}, revision='0')
    except TaskError as refused:
        outcome = refused

    stored = file_keyring.get(row['id'])
    assert dict(stored.scopes) == {'collection': ('docs',)}
    assert outcome is not None
    assert (outcome.code, getattr(outcome, 'field', None), str(outcome)) == (
        TaskError.INVALID_ARGUMENT,
        'revision',
        STALE,
    )


@pytest.mark.asyncio
async def test_a_save_from_the_revision_the_row_holds_is_written(file_keyring):
    conn = _conn()
    row = await _created(conn)
    first = await _call(conn, 'update', credentialId=row['id'], scopes={'collection': ['docs']}, revision='0')

    second = await _call(conn, 'update', credentialId=row['id'], scopes={'collection': ['logs']}, revision='1')

    assert first.get('revision') == '1' and second.get('revision') == '2'
    assert dict(file_keyring.get(row['id']).scopes) == {'collection': ('logs',)}


@pytest.mark.asyncio
@pytest.mark.parametrize('revision', [7, '', 'x' * 300, ['0']])
async def test_a_revision_that_is_not_one_is_refused_naming_it(file_keyring, revision):
    conn = _conn()
    row = await _created(conn)

    outcome = None
    try:
        await _call(conn, 'update', credentialId=row['id'], scopes={'collection': ['docs']}, revision=revision)
    except TaskError as refused:
        outcome = refused

    assert outcome is not None and getattr(outcome, 'field', None) == 'revision'
    assert dict(file_keyring.get(row['id']).scopes) != {'collection': ('docs',)}
