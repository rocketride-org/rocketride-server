# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
An HTTP API connection that changes how its credential is sent keeps its secret headers.

The Basic user name and the API key header's name travel to the same API URL as every other credential of the
connection, so they decide nothing about where a key goes (``"sending": false``): a save that moves the connection
to Basic or to an API key header, or renames either, edits its secret fields, and the secret headers it already
holds are kept. The API URL still decides where the keys go.

Run with the real HTTP API form, as the engine resolves it from the node's services file.
"""

import pytest

from ai.credentials.credential_types import credential_types, sending_fields
from ai.credentials.credentials_file import FileKeyringBackend
from ai.credentials.keyring import keyring_backend, secret_fields, set_keyring_backend
from ai.modules.task.types import TaskError

from .test_cmd_credentials import _call, _conn, served_scope_settings  # noqa: F401 - the fixture applies

URL = 'https://api.example.com/v2'
HEADERS = 'X-Tenant-Secret: tenant-header-value-0001'
TOKEN = 'bearer-token-value-0001'
PASSWORD = 'basic-password-value-0001'
KEY = 'header-key-value-0001'


@pytest.fixture
def file_keyring(tmp_path):
    """The open-source file keyring, registered for the test."""
    ring = FileKeyringBackend(str(tmp_path / 'credentials.json'))
    before = keyring_backend()
    set_keyring_backend(ring)
    yield ring
    set_keyring_backend(before)


def _destination(fields):
    """
    Where the form shows the key going: the HTTP API type's sending fields among those it saves.

    Args:
        fields: The plain fields the save sends.

    Returns:
        The sending fields by name; one left out is read as its default.
    """
    sending = sending_fields(credential_types().get('http'))
    return {name: value for name, value in fields.items() if name in sending}


async def _create(conn):
    """An HTTP API connection sending a bearer token, holding secret headers too."""
    return await _call(
        conn,
        'create',
        type='http',
        scope='user',
        name='Orders API',
        fields={'apiUrl': URL, 'credentialMode': 'bearer'},
        secretFields={'bearer.apiToken': TOKEN, 'apiHeaders': HEADERS},
    )


def test_the_user_name_and_the_header_name_are_no_sending_fields():
    sending = sending_fields(credential_types().get('http'))

    assert 'apiUrl' in sending
    assert 'basic.apiUsername' not in sending and 'apiKey.apiHeaderName' not in sending


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'mode, plain, secret',
    [
        ('basic', {'basic.apiUsername': 'robot'}, {'basic.apiPassword': PASSWORD}),
        ('apiKey', {'apiKey.apiHeaderName': 'X-API-Key'}, {'apiKey.apiToken': KEY}),
    ],
)
async def test_changing_how_the_credential_is_sent_keeps_the_secret_headers(file_keyring, mode, plain, secret):
    conn = _conn()
    created = await _create(conn)
    fields = {'apiUrl': URL, 'credentialMode': mode, **plain}

    await _call(
        conn,
        'update',
        credentialId=created['id'],
        fields=fields,
        secretFields=secret,
        clearSecretFields=['bearer.apiToken'],
        destination=_destination(fields),
    )

    assert file_keyring.get(created['id']).fields.get('credentialMode') == mode
    assert secret_fields(file_keyring.secret(created['id'])) == {'apiHeaders': HEADERS, **secret}


@pytest.mark.asyncio
async def test_changing_the_api_url_without_the_keys_is_still_refused(file_keyring):
    conn = _conn()
    created = await _create(conn)
    fields = {'apiUrl': 'https://elsewhere.example.com', 'credentialMode': 'bearer'}

    with pytest.raises(TaskError):
        await _call(conn, 'update', credentialId=created['id'], fields=fields, destination=_destination(fields))

    assert file_keyring.get(created['id']).fields.get('apiUrl') == URL
