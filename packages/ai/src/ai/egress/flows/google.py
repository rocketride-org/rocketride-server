# =============================================================================
# MIT License
# Copyright (c) 2024 RocketRide Inc.
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
# =============================================================================

"""
Google's service-account token trade: ``google-service-account-<scope>`` (egress plan §6.1).

A Google Cloud service account reaches Google's APIs as itself with a key the
keyring keeps: the key file's JSON as Google issues it, the connection's one
secret field ``serviceAccountKey``. Before a request the relay asks this flow
for an ``accessToken``, and the type's placement writes it
(``Bearer $accessToken``, as a header or as gRPC metadata). The engine holds
neither the key nor the token.

How a token is minted (the OAuth 2.0 JWT bearer grant, RFC 7523):

- An assertion is built and signed RS256 with the key's ``private_key``:
  header ``{alg: RS256, typ: JWT, kid: private_key_id}``, claims
  ``{iss: client_email, scope, aud, iat, exp}``. ``iat`` is a few seconds back
  (:data:`SKEW`), since Google refuses one in the future; ``exp`` is an hour
  after it.
- It is posted to Google's token endpoint, :data:`TOKEN_URI`, over the
  relay's own upstream client, so the destination checks apply. ``aud`` and
  the endpoint are always that one: a key file whose ``token_uri`` names any
  other is refused, so the signed assertion never goes elsewhere.
- The scope is the flow's, fixed per registered name, never the user's:
  :data:`SCOPES`. A type names the flow whose scope its API takes.
- The kept tokens, the one mint at a time per key, the refusal cache and the
  endpoint's answer are the shared ones (:class:`._cached.CachedTokenFlow`).
  A token is keyed by the account's address and a SHA-256 of its private
  key, never the key file.

The signed assertion is a credential for an hour: it is never kept, logged
or named. The relay judges a request with a stand-in before it asks this
flow, so a request its rules refuse signs nothing and mints nothing. A
refusal of the key (``invalid_grant``, ``invalid_client``,
``unauthorized_client``) is ``401 auth_required``. A message names the
connection's type and at most a field's name or Google's error code:
nothing of the key, its address or the assertion.

Domain-wide delegation (a ``sub`` claim naming a person, for the Google
Workspace service mode) is not here: it needs a decision of its own.
"""

from __future__ import annotations

import base64
import json
import re
import time
from typing import Any, Callable, Mapping, Optional, Tuple

import httpx

from ..identity import Grant
from . import FlowError
from ._cached import CAPACITY, MINT_TIMEOUT, CachedTokenFlow, Key, digest, read_answer

__all__ = ['SCOPES', 'SKEW', 'TOKEN_URI', 'GoogleServiceAccount', 'key_problem']

#: Google's OAuth 2.0 token endpoint: the assertion's audience, and the only place it is sent.
TOKEN_URI = 'https://oauth2.googleapis.com/token'

#: The JWT bearer grant's type (RFC 7523).
GRANT_TYPE = 'urn:ietf:params:oauth:grant-type:jwt-bearer'

#: Seconds ``iat`` is set back: Google refuses an assertion issued in its future.
SKEW = 30

#: Seconds an assertion is good for after ``iat``: Google's most.
ASSERTION_LIFE = 3600

#: Each flow by name, with the OAuth scope its tokens are minted with.
SCOPES: Mapping[str, str] = {
    'google-service-account-datastore': 'https://www.googleapis.com/auth/datastore',
    'google-service-account-storage': 'https://www.googleapis.com/auth/devstorage.read_write',
    'google-service-account-cloud-platform': 'https://www.googleapis.com/auth/cloud-platform',
}

#: The key file's field: the one secret a connection of such a type holds.
KEY_FIELD = 'serviceAccountKey'

#: A service account's address, as a JWT's ``iss`` carries it.
_EMAIL = re.compile(r'[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,253}')

#: A key's ID, as a JWT header's ``kid`` carries it.
_KEY_ID = re.compile(r'[A-Za-z0-9_-]{1,128}')

#: The longest key file read.
_MAX_KEY = 16 * 1024

#: The endpoint's error codes that refuse the key: a deleted or disabled key or
#: account, a revoked grant. A person must fix them.
_REFUSALS = frozenset({'invalid_grant', 'invalid_client', 'unauthorized_client'})


def _read_key(text: Any) -> Tuple[Optional[Tuple[str, str, Optional[str]]], Optional[str]]:
    """
    A key file's account address, private key and key ID, or why it cannot be used.

    Args:
        text: The connection's ``serviceAccountKey``.

    Returns:
        ``((client_email, private_key, private_key_id or None), None)``, or
        ``(None, problem)``: a sentence naming what is wrong, never a value.
    """
    # Step 1: one JSON object, of a size a key file has
    if not isinstance(text, str) or not text.strip():
        return None, 'is empty'
    if len(text) > _MAX_KEY:
        return None, 'is longer than a service account key file'
    try:
        document = json.loads(text)
    except (ValueError, RecursionError):
        return None, "is not a key file's JSON"
    if not isinstance(document, dict):
        return None, "is not a key file's JSON"

    # Step 2: a service account's key, sent to Google's endpoint only
    if document.get('type') != 'service_account':
        return None, 'is not a service account key (its type is not service_account)'
    token_uri = document.get('token_uri')
    if token_uri is not None and token_uri != TOKEN_URI:
        return None, f"names a token endpoint other than Google's ({TOKEN_URI})"
    email = document.get('client_email')
    if not isinstance(email, str) or not _EMAIL.fullmatch(email):
        return None, 'has no service account address (client_email)'
    key_id = document.get('private_key_id')
    if key_id is not None and (not isinstance(key_id, str) or not _KEY_ID.fullmatch(key_id)):
        return None, 'has a private_key_id that is not a key ID'
    private_key = document.get('private_key')
    if not isinstance(private_key, str) or not private_key.lstrip().startswith('-----BEGIN'):
        return None, 'has no private key (private_key)'
    return (email, private_key, key_id), None


def _load_signing_key(private_key: str) -> Any:
    """
    The RSA private key a key file holds, ready to sign.

    Args:
        private_key: The PEM text.

    Returns:
        The key (``cryptography``'s ``RSAPrivateKey``).

    Raises:
        ValueError: Not an unencrypted PEM RSA private key. The message is
            fixed: it never carries the parser's own text.
    """
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    try:
        key = serialization.load_pem_private_key(private_key.encode('utf-8'), password=None)
    except Exception:  # noqa: BLE001 - its text could quote the key: replaced
        raise ValueError('not a PEM private key') from None
    if not isinstance(key, rsa.RSAPrivateKey):
        raise ValueError('not an RSA key')
    return key


def key_problem(text: Any) -> Optional[str]:
    """
    Why a ``serviceAccountKey`` cannot be used, as the keyring is asked to save it; None when it can.

    Args:
        text: The key file's JSON.

    Returns:
        A sentence naming the field and what is wrong, never a value; or None.
    """
    read, problem = _read_key(text)
    if problem is not None:
        return f'{KEY_FIELD} {problem}'
    try:
        _load_signing_key(read[1])
    except ValueError:
        return f'{KEY_FIELD} has a private key that is not an unencrypted RSA key'
    return None


def _b64(data: bytes) -> bytes:
    """Base64url without padding, as a JWT writes each part."""
    return base64.urlsafe_b64encode(data).rstrip(b'=')


class GoogleServiceAccount(CachedTokenFlow):
    """
    The JWT bearer grant with a Google Cloud service account's key, for one OAuth scope.

    Attributes:
        name: ``google-service-account-<scope>`` (a key of :data:`SCOPES`).
        scope: The scope its tokens are minted with.
        required: ``serviceAccountKey``.
        provides: ``accessToken``.
    """

    required = frozenset({KEY_FIELD})
    provides = frozenset({'accessToken'})
    issuer = 'Google'
    secret_noun = 'service account key'
    refusals = _REFUSALS

    def __init__(
        self,
        name: str,
        *,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
        capacity: int = CAPACITY,
        timeout: float = MINT_TIMEOUT,
    ) -> None:
        """
        Create the flow for one registered name, keeping no token yet.

        Args:
            name: A key of :data:`SCOPES`.
            clock: Seconds on a clock that never goes back (a test's stand-in).
            wall: Seconds since the epoch, for the assertion's ``iat`` (a test's stand-in).
            capacity: How many keys keep a token at once.
            timeout: Seconds a whole mint may take.

        Raises:
            ValueError: A name with no scope.
        """
        if name not in SCOPES:
            raise ValueError(f'No Google service account flow is named {name!r}')
        super().__init__(clock=clock, capacity=capacity, timeout=timeout)
        self.name = name
        self.scope = SCOPES[name]
        self._wall = wall

    def check(self, secrets: Mapping[str, Any]) -> Optional[str]:
        """
        Why a connection's secret fields cannot be used by this flow, as they are saved; None when they can.

        Args:
            secrets: The secret fields given, by name.

        Returns:
            A sentence naming the field, never a value; or None.
        """
        if KEY_FIELD not in secrets:
            return None
        return key_problem(secrets[KEY_FIELD])

    def _credentials(self, grant: Grant) -> Tuple[Key, Tuple[str, str, Optional[str]]]:
        """
        The key file read and checked, and the key a token is kept under.

        Args:
            grant: The connection's grant.

        Returns:
            ``((client_email, sha256(private_key)), (client_email, private_key, private_key_id))``.

        Raises:
            FlowError: 403 ``credential_incomplete`` when the connection holds
                no key file; 403 ``unsupported_credential`` for one that cannot
                be used. The message names the field, never a value.
        """
        text = grant.value(KEY_FIELD)
        if not isinstance(text, str) or not text:
            raise FlowError(403, 'credential_incomplete', f'The {grant.provider} connection has no {KEY_FIELD} field')
        read, problem = _read_key(text)
        if problem is not None:
            raise FlowError(403, 'unsupported_credential', f"The {grant.provider} connection's {KEY_FIELD} {problem}")
        email, private_key, _ = read
        return (email, digest(private_key)), read

    def _assertion(self, provider: str, email: str, private_key: str, key_id: Optional[str]) -> str:
        """
        The signed assertion for one mint: a credential for an hour, handed straight to the request.

        Args:
            provider: The connection's type, which a refusal names.
            email: The account's address.
            private_key: The key's PEM text.
            key_id: The key's ID, or None.

        Returns:
            The JWT.

        Raises:
            FlowError: 403 ``unsupported_credential`` for a private key that
                cannot sign.
        """
        try:
            key = _load_signing_key(private_key)
        except ValueError:
            raise FlowError(
                403,
                'unsupported_credential',
                f"The {provider} connection's {KEY_FIELD} has a private key that is not an unencrypted RSA key",
            ) from None
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import padding

        issued = int(self._wall()) - SKEW
        header = {'alg': 'RS256', 'typ': 'JWT', **({'kid': key_id} if key_id else {})}
        claims = {'iss': email, 'scope': self.scope, 'aud': TOKEN_URI, 'iat': issued, 'exp': issued + ASSERTION_LIFE}
        signing_input = b'.'.join(
            _b64(json.dumps(part, separators=(',', ':')).encode('utf-8')) for part in (header, claims)
        )
        signature = key.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())
        return (signing_input + b'.' + _b64(signature)).decode('ascii')

    async def _exchange(self, provider: str, material: Any, client: httpx.AsyncClient) -> Tuple[int, bytes]:
        """
        Sign the assertion, send the token request and read its answer.

        Args:
            provider: The connection's type.
            material: ``(client_email, private_key, private_key_id)``, checked.
            client: The relay's upstream client.

        Returns:
            ``(status, the answer's body)``.

        Raises:
            FlowError: A private key that cannot sign.
            ValueError: An answer longer than ``_cached.MAX_ANSWER``.
            Exception: Whatever sending or reading raised.
        """
        email, private_key, key_id = material
        request = client.build_request(
            'POST',
            TOKEN_URI,
            data={'grant_type': GRANT_TYPE, 'assertion': self._assertion(provider, email, private_key, key_id)},
            headers={'accept': 'application/json'},
            timeout=httpx.Timeout(self._timeout),
        )
        return await read_answer(await client.send(request, stream=True))


#: The flows the proxy runs, one per scope, registered by the egress package.
FLOWS = tuple(GoogleServiceAccount(name) for name in SCOPES)
