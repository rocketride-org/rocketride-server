# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
db_firestore's credentials sign their own tokens, so no token is fetched over HTTP.

The SDK's gRPC channel authorizes every call through google-auth's
``AuthMetadataPlugin`` with a ``Request`` the SDK builds on a plain ``requests``
session (google/api_core/grpc_helpers.py:308-315). That session takes a proxy, a
certificate bundle and a ``.netrc`` login from the engine's environment, and the
channel takes no ``Request`` of its caller's. Credentials that refresh through it
would carry the key's signed assertion to the token endpoint on it.

These build the real google-auth credentials from a key generated here and run
them through the real plugin with the SDK's own ``Request``, as the channel does,
with the proxy, CA-bundle and ``.netrc`` variables set. The Firestore client is
stood in (it would open a channel), and ``requests``' send is the network
boundary: it records what would be sent and sends nothing.
"""

import importlib
import json
import sys
import types

import pytest

pytest.importorskip('google.oauth2.service_account')
pytest.importorskip('google.auth.transport.grpc')

from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import rsa  # noqa: E402

#: The service Firestore's gRPC transport names as its host (transports/base.py:49)
FIRESTORE_HOST = 'firestore.googleapis.com'


class _Client:
    """Stand-in for ``firestore.Client``: records what it was built with."""

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.project = kwargs.get('project')
        self._emulator_host = None


class _TokenEndpoint:
    """A refresh ``Request``: records every request it would send and answers as Google's token endpoint."""

    def __init__(self):
        self.sent = []

    def __call__(self, url, method='GET', body=None, headers=None, timeout=None, **kwargs):
        self.sent.append(url)
        return types.SimpleNamespace(
            status=200,
            headers={},
            data=json.dumps({'access_token': 'fetched-token', 'expires_in': 3600}).encode(),
        )


def _key() -> str:
    """A service account key file with a private key made for this run."""
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = private.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode()
    return json.dumps(
        {
            'type': 'service_account',
            'project_id': 'acme',
            'private_key_id': 'key-1',
            'private_key': pem,
            'client_email': 'reader@acme.iam.gserviceaccount.com',
            'token_uri': 'https://oauth2.googleapis.com/token',
        }
    )


@pytest.fixture
def glb(monkeypatch):
    """The node's IGlobal module, with the installer and the Firestore client stood in; google-auth is real."""
    depends = types.ModuleType('depends')
    depends.depends = lambda *a, **k: None
    monkeypatch.setitem(sys.modules, 'depends', depends)
    module = importlib.import_module('nodes.db_firestore.IGlobal')
    monkeypatch.setattr(module, 'firestore', types.SimpleNamespace(Client=_Client))
    return module


def _environment(monkeypatch, tmp_path):
    """What the engine's environment offers a session that trusts it: a .netrc login, proxies and CA bundles."""
    import requests

    netrc = tmp_path / 'netrc'
    netrc.write_text('default login netrc-user password netrc-pw\n', encoding='utf-8')
    monkeypatch.setenv('NETRC', str(netrc))
    monkeypatch.setattr(requests.sessions, 'get_netrc_auth', lambda url, raise_errors=False: ('netrc-user', 'netrc-pw'))
    for name in ('HTTPS_PROXY', 'HTTP_PROXY'):
        # An address nothing answers on: a request through it fails
        monkeypatch.setenv(name, 'http://127.0.0.1:9')
    for name in ('REQUESTS_CA_BUNDLE', 'SSL_CERT_FILE'):
        monkeypatch.setenv(name, str(tmp_path / 'no-such-bundle.pem'))


def test_the_channel_authorizes_every_call_without_a_request_on_a_session_that_reads_the_environment(
    glb, monkeypatch, tmp_path
):
    """
    With every variable a requests session would read set, two authorized calls send nothing and open no session.

    The plugin is given the SDK's own refresh Request, built as google/api_core/grpc_helpers.py:308 builds it
    (a plain requests session under it). Every requests session built during the calls is recorded, and
    every send on any session: a refresh through that Request would be one, carrying the key's signed
    assertion through the environment's proxy with its .netrc login. The send is stopped before the network.

    Before: the credentials refreshed through that Request, a POST to the key's token endpoint.
    """
    import requests
    from google.auth.transport.grpc import AuthMetadataPlugin
    from google.auth.transport.requests import Request

    _environment(monkeypatch, tmp_path)
    client = glb.keyed_client({'serviceAccountKey': _key()}, 'acme', '(default)')
    # As google/api_core/grpc_helpers.py:308-315 builds them for the channel
    plugin = AuthMetadataPlugin(client.kwargs['credentials'], Request(), default_host=FIRESTORE_HOST)

    built, sent = [], []
    real_init = requests.Session.__init__

    def init(self, *args, **kwargs):
        built.append(self)
        real_init(self, *args, **kwargs)

    def send(self, request, **kwargs):
        sent.append(request.url)
        raise requests.exceptions.ConnectionError('stopped before the network')

    monkeypatch.setattr(requests.Session, '__init__', init)
    monkeypatch.setattr(requests.Session, 'send', send)

    context = types.SimpleNamespace(
        method_name='RunQuery', service_url=f'https://{FIRESTORE_HOST}/google.firestore.v1.Firestore'
    )
    given = []
    # Two calls: the first refreshes, the second uses what the first minted
    for _ in range(2):
        plugin(context, lambda metadata, error: given.append((dict(metadata), error)))

    assert sent == [], 'a request was sent'
    assert built == [], 'a requests session was built'
    assert len(given) == 2
    for metadata, error in given:
        assert error is None
        token = metadata['authorization'].removeprefix('Bearer ')
        assert token.count('.') == 2, 'a token the key signed itself'


def test_the_credentials_name_the_datastore_scope_in_the_token_they_sign(glb):
    """
    A self-signed token carries its scope as a claim, which is what Firestore authorizes the call by.

    Before: the refresh fetched an opaque token from the token endpoint, which carries no claims.
    """
    import base64

    client = glb.keyed_client({'serviceAccountKey': _key()}, 'acme', '(default)')
    credentials = client.kwargs['credentials']
    endpoint = _TokenEndpoint()
    credentials.refresh(endpoint)

    assert endpoint.sent == []
    body = credentials.token.split('.')[1]
    claims = json.loads(base64.urlsafe_b64decode(body + '=' * (-len(body) % 4)))
    assert claims['scope'] == 'https://www.googleapis.com/auth/datastore'
    assert claims['iss'] == 'reader@acme.iam.gserviceaccount.com'
