# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
"May write" on a database connection: on for a new one, and switched off or on without its passwords.

A new connection allows everything, writing included, until its owner says otherwise. Whether a node is handed
the write login decides nothing about where a key goes, so an update that changes only ``mayWrite`` needs no key.
"""

import pytest

from ai.credentials.credentials_file import FileKeyringBackend
from ai.credentials.keyring import keyring_backend, set_keyring_backend
from ai.modules.task.types import TaskError

from .test_cmd_credentials import _call, _conn, served_scope_settings  # noqa: F401 - the fixture applies

FIELDS = {'host': 'db.example.com', 'port': 3306, 'user': 'owner'}
PASSWORD = 'db-owner-password-0001'  # gitleaks:allow (a fixture)


@pytest.fixture
def file_keyring(tmp_path):
    """The open-source file keyring, registered for the test."""
    ring = FileKeyringBackend(str(tmp_path / 'credentials.json'))
    before = keyring_backend()
    set_keyring_backend(ring)
    yield ring
    set_keyring_backend(before)


async def _create(conn, **fields):
    return await _call(
        conn,
        'create',
        type='mysql',
        scope='user',
        name='Sales DB',
        fields={**FIELDS, **fields},
        secretFields={'password': PASSWORD},
    )


@pytest.mark.asyncio
async def test_a_new_database_connection_given_only_its_required_fields_may_write(file_keyring):
    created = await _create(_conn())

    assert file_keyring.get(created['id']).fields.get('mayWrite') is True


@pytest.mark.asyncio
async def test_a_new_connection_its_owner_made_read_only_stays_so(file_keyring):
    created = await _create(_conn(), mayWrite=False)

    assert file_keyring.get(created['id']).fields.get('mayWrite') is False


@pytest.mark.asyncio
@pytest.mark.parametrize('may_write', [False, True])
async def test_switching_may_write_needs_no_password(file_keyring, may_write):
    conn = _conn()
    created = await _create(conn, mayWrite=not may_write)

    refused = None
    try:
        await _call(conn, 'update', credentialId=created['id'], fields={**FIELDS, 'mayWrite': may_write})
    except TaskError as error:
        refused = error

    assert refused is None
    assert file_keyring.get(created['id']).fields.get('mayWrite') is may_write


@pytest.mark.asyncio
async def test_moving_the_host_still_needs_the_password(file_keyring):
    conn = _conn()
    created = await _create(conn)

    refused = None
    try:
        await _call(conn, 'update', credentialId=created['id'], fields={**FIELDS, 'host': 'elsewhere.example.com'})
    except TaskError as error:
        refused = error

    assert refused is not None and getattr(refused, 'field', '').startswith('fields.')
