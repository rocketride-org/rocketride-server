# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
An n8n connection that changes its webhook auth keeps its API key.

The webhook auth is the n8n connection's credential mode. A mode's plain field (the Basic user, the header's
name) goes to the same URL as every other credential of the connection, so it decides nothing about where a key
goes (``"sending": false``): a save that moves the connection from no webhook auth to Basic or Header auth edits
its secret fields, and the public API key it already holds is kept. The URL still decides where the keys go.
A key of the mode it leaves is named in ``clearSecretFields``, a required one included: a connection holds no
field of another mode.

Run with the real n8n form, as the engine resolves it from the node's services file.
"""

import pytest

from ai.credentials.credential_types import credential_types, sending_fields
from ai.credentials.credentials_file import FileKeyringBackend
from ai.credentials.keyring import keyring_backend, secret_fields, set_keyring_backend
from ai.modules.task.types import TaskError

from .test_cmd_credentials import _call, _conn, served_scope_settings  # noqa: F401 - the fixture applies

URL = 'https://n8n.example.com'
APIKEY = 'n8n-public-api-key-0001'
PASSWORD = 'webhook-password-0001'
HEADER_VALUE = 'webhook-header-value-0001'
TOKEN = 'webhook-bearer-token-0001'
JWT = 'webhook-jwt-0001'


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
    Where the form shows the key going: the n8n type's sending fields among those it saves.

    Args:
        fields: The plain fields the save sends.

    Returns:
        The sending fields by name; one left out is read as its default.
    """
    sending = sending_fields(credential_types().get('n8n'))
    return {name: value for name, value in fields.items() if name in sending}


async def _create(conn):
    """An n8n connection with no webhook auth, holding the public API key."""
    return await _call(
        conn,
        'create',
        type='n8n',
        scope='user',
        name='Automations',
        fields={'url': URL, 'credentialMode': 'none'},
        secretFields={'apikey': APIKEY},
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'mode, plain, secret',
    [
        ('basic', {'basic.webhookUser': 'robot'}, {'basic.webhookPassword': PASSWORD}),
        ('header', {'header.webhookHeaderName': 'X-Hook-Auth'}, {'header.webhookHeaderValue': HEADER_VALUE}),
    ],
)
async def test_changing_the_webhook_auth_keeps_the_api_key(file_keyring, mode, plain, secret):
    conn = _conn()
    created = await _create(conn)
    fields = {'url': URL, 'credentialMode': mode, **plain}

    await _call(
        conn,
        'update',
        credentialId=created['id'],
        fields=fields,
        secretFields=secret,
        destination=_destination(fields),
    )

    assert file_keyring.get(created['id']).fields.get('credentialMode') == mode
    assert secret_fields(file_keyring.secret(created['id'])) == {'apikey': APIKEY, **secret}


async def _create_bearer(conn):
    """An n8n connection with bearer webhook auth, holding the public API key and the bearer token."""
    return await _call(
        conn,
        'create',
        type='n8n',
        scope='user',
        name='Automations',
        fields={'url': URL, 'credentialMode': 'bearer'},
        secretFields={'apikey': APIKEY, 'bearer.webhookToken': TOKEN},
    )


@pytest.mark.asyncio
async def test_leaving_a_mode_names_its_required_key_in_clear_secret_fields(file_keyring):
    conn = _conn()
    created = await _create_bearer(conn)
    fields = {'url': URL, 'credentialMode': 'jwt'}

    await _call(
        conn,
        'update',
        credentialId=created['id'],
        fields=fields,
        secretFields={'jwt.webhookToken': JWT},
        clearSecretFields=['bearer.webhookToken'],
        destination=_destination(fields),
    )

    assert secret_fields(file_keyring.secret(created['id'])) == {'apikey': APIKEY, 'jwt.webhookToken': JWT}


@pytest.mark.asyncio
async def test_leaving_a_mode_without_naming_its_key_is_refused(file_keyring):
    conn = _conn()
    created = await _create_bearer(conn)
    fields = {'url': URL, 'credentialMode': 'jwt'}

    refused = None
    try:
        await _call(
            conn,
            'update',
            credentialId=created['id'],
            fields=fields,
            secretFields={'jwt.webhookToken': JWT},
            destination=_destination(fields),
        )
    except TaskError as error:
        refused = error

    assert refused is not None and 'bearer.webhookToken' in str(refused)
    assert secret_fields(file_keyring.secret(created['id'])) == {'apikey': APIKEY, 'bearer.webhookToken': TOKEN}


def test_the_webhook_user_and_header_name_decide_nothing_about_where_a_key_goes():
    sending = sending_fields(credential_types().get('n8n'))

    assert 'basic.webhookUser' not in sending and 'header.webhookHeaderName' not in sending
    assert 'url' in sending


@pytest.mark.asyncio
async def test_moving_the_url_still_needs_the_key(file_keyring):
    conn = _conn()
    created = await _create(conn)

    refused = None
    try:
        await _call(
            conn,
            'update',
            credentialId=created['id'],
            fields={'url': 'https://elsewhere.example.com', 'credentialMode': 'none'},
        )
    except TaskError as error:
        refused = error

    assert refused is not None and getattr(refused, 'field', '') == 'fields.url'
    assert secret_fields(file_keyring.secret(created['id'])) == {'apikey': APIKEY}
