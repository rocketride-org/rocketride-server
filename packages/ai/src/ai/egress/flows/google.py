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
or named. The relay judges a request against its type's allow and deny rules
with a stand-in before it asks this flow, so a request those rules refuse
signs nothing and mints nothing. (A body-target refusal comes after the
mint, as for every token flow: the token never reaches the engine.) A
refusal of the key (``invalid_grant``, ``invalid_client``,
``unauthorized_client``) is ``401 auth_required``; Google answers
``invalid_grant`` too when the proxy's clock is far off (``iat`` more than
:data:`SKEW` seconds in Google's future, or the assertion already expired),
which reads as a key to fix: keep the server's clock synchronised. A
message names the connection's type and at most a field's name or Google's
error code: nothing of the key, its address or the assertion.

The key is read once per key (kept by a digest of its PEM) and signs on a
worker thread, never on the proxy's loop. Its size is bounded before it is
validated (:data:`KEY_BITS`, 2048 to 4096 bits): OpenSSL's check of a large
RSA key takes seconds to tens of seconds.

Domain-wide delegation (a ``sub`` claim naming a person, for the Google
Workspace service mode) is not here: it needs a decision of its own.
"""

from __future__ import annotations

import asyncio
import base64
import json
import re
import threading
import time
from collections import OrderedDict
from typing import Any, Callable, Iterable, Mapping, Optional, Tuple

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
    # for a node that only reads: its token itself cannot write, whatever a rule lets through
    'google-service-account-storage-read': 'https://www.googleapis.com/auth/devstorage.read_only',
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

#: The longest private key PEM read: a 4096-bit PKCS #8 key is about 3.3 KB.
_MAX_PEM = 4 * 1024

#: The RSA key sizes taken: Google issues 2048-bit keys; up to 4096 is accepted.
KEY_BITS = frozenset({2048, 3072, 4096})

#: How many loaded keys are kept, so a key is parsed once, not at every mint.
_LOADED_KEYS = 256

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
        ValueError: Not an unencrypted PEM RSA private key of
            :data:`KEY_BITS` bits. The message is fixed: it never carries the
            parser's own text, and it is raised outside the parser's error,
            so it holds no reference to it (or to the frames the key was in).

    The key's size is checked before the key is validated: OpenSSL's check of
    an RSA key grows steeply with its size (seconds at 8192 bits, tens of
    seconds at 16384), so the PEM's length is capped first, then the key is
    read without that check and refused unless its size is one Google
    issues, and only then read again with it.
    """
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    # Step 1: a PEM no longer than a 4096-bit key's
    if len(private_key) > _MAX_PEM:
        raise ValueError('not a key of the size Google issues')
    data = private_key.encode('utf-8', 'surrogatepass')

    # Step 2: its size, read without OpenSSL's slow check
    bad = None
    try:
        quick = serialization.load_pem_private_key(data, password=None, unsafe_skip_rsa_key_validation=True)
    except Exception:  # noqa: BLE001 - its text could quote the key: replaced, outside this block
        bad = 'not a PEM private key'
    if bad is None and not isinstance(quick, rsa.RSAPrivateKey):
        bad = 'not an RSA key'
    if bad is None and quick.key_size not in KEY_BITS:
        bad = 'not a key of the size Google issues'
    quick = None
    if bad is not None:
        raise ValueError(bad)

    # Step 3: the key itself, checked in full now that its size is bounded
    try:
        key = serialization.load_pem_private_key(data, password=None)
    except Exception:  # noqa: BLE001 - as above
        bad = 'not a PEM private key'
    if bad is not None:
        raise ValueError(bad)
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
        return f'{KEY_FIELD} has a private key that is not an unencrypted RSA key of 2048 to 4096 bits'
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
        secret: ``serviceAccountKey``.
        provides: ``accessToken``.
    """

    required = frozenset({KEY_FIELD})
    secret = frozenset({KEY_FIELD})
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
        # Keys already read, by a digest of their PEM: a key is parsed and
        # checked once, not at every mint. Read and written from the worker
        # threads that sign, so under a lock
        self._keys: 'OrderedDict[str, Any]' = OrderedDict()
        self._keys_lock = threading.Lock()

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

    def _credentials(self, grant: Grant) -> Tuple[Key, Tuple[str, str, Optional[str], Grant]]:
        """
        The key file read and checked, and the key a token is kept under.

        Args:
            grant: The connection's grant.

        Returns:
            ``((client_email, sha256(private_key), private_key_id or ''), (client_email, private_key, private_key_id, grant))``:
            the grant goes with the mint, so a key loaded for a grant read
            before its row's forget is not kept (:meth:`_signing_key`).

        Raises:
            FlowError: 403 ``credential_incomplete`` when the connection holds
                no key file among its secret fields, saying to save it again;
                403 ``unsupported_credential`` for one that cannot be used.
                The message names the field, never a value.
        """
        # The key file is read from the connection's SECRET fields only: the
        # loader refuses a type declaring it plain (a value there would be
        # stored unsealed and listed, never checked at save), so one among the
        # plain fields mints nothing (fail closed)
        text = grant.secrets.get(KEY_FIELD)
        if not isinstance(text, str) or not text:
            raise FlowError(
                403,
                'credential_incomplete',
                f'The {grant.provider} connection has no secret {KEY_FIELD} field: save the connection again '
                f'with its key file',
            )
        read, problem = _read_key(text)
        if problem is not None:
            raise FlowError(403, 'unsupported_credential', f"The {grant.provider} connection's {KEY_FIELD} {problem}")
        # The token and a refusal are kept per credential the assertion is
        # signed as: its account, its key and the key ID it names (kid). The
        # parsed key stays per PEM digest (_signing_key): the ID does not change parsing
        email, private_key, key_id = read
        return (email, digest(private_key), key_id or ''), (email, private_key, key_id, grant)

    def _forget_keys(self, keys: Iterable[Key]) -> None:
        """
        Drop the loaded private keys of a forgotten keyring row: a key is kept by its PEM's digest, a token key's second part.

        Another row with the same key file loads it again at its next mint.

        Args:
            keys: The token keys :meth:`forget_row` dropped: ``(client_email, sha256(private_key), key_id)``.
        """
        with self._keys_lock:
            for key in keys:
                self._keys.pop(key[1], None)

    def _signing_key(self, private_key: str, grant: Grant) -> Optional[Any]:
        """
        A key file's private key, read once and kept by a digest of its PEM.

        Args:
            private_key: The PEM text.
            grant: The mint's grant (:meth:`_credentials`).

        Returns:
            The key, or None when it is no unencrypted RSA key of a size taken.
        """
        name = digest(private_key)
        with self._keys_lock:
            kept = self._keys.get(name)
            if kept is not None:
                self._keys.move_to_end(name)
                return kept
        try:
            key = _load_signing_key(private_key)
        except ValueError:
            return None
        with self._keys_lock:
            # A grant read before its row's forget may be the row's old key:
            # this mint signs with it, nothing keeps it (forget_row records
            # the forget before it drops, so a forget after this check drops
            # it here, and _settle drops it once the mint ends)
            if self._forgotten_since(grant.row_id, grant.read):
                return key
            self._keys[name] = key
            while len(self._keys) > _LOADED_KEYS:
                self._keys.popitem(last=False)
        return key

    def _assertion(self, provider: str, email: str, private_key: str, key_id: Optional[str], grant: Grant) -> str:
        """
        The signed assertion for one mint: a credential for an hour, handed straight to the request.

        Runs on a worker thread (:meth:`_exchange`): reading a key and signing
        take CPU the proxy's loop must not wait on.

        Args:
            provider: The connection's type, which a refusal names.
            email: The account's address.
            private_key: The key's PEM text.
            key_id: The key's ID, or None.
            grant: The mint's grant, whose row and read decide whether a loaded key is kept.

        Returns:
            The JWT.

        Raises:
            FlowError: 403 ``unsupported_credential`` for a private key that
                cannot sign. Raised with no parser error as its cause or
                context.
        """
        key = self._signing_key(private_key, grant)
        if key is None:
            raise FlowError(
                403,
                'unsupported_credential',
                f"The {provider} connection's {KEY_FIELD} has a private key that is not an unencrypted RSA key "
                'of 2048 to 4096 bits',
            )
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
            material: ``(client_email, private_key, private_key_id, grant)``, checked (:meth:`_credentials`).
            client: The relay's upstream client.

        Returns:
            ``(status, the answer's body)``.

        Raises:
            FlowError: A private key that cannot sign.
            ValueError: An answer longer than ``_cached.MAX_ANSWER``.
            Exception: Whatever sending or reading raised.
        """
        email, private_key, key_id, grant = material
        assertion = await asyncio.to_thread(self._assertion, provider, email, private_key, key_id, grant)
        request = client.build_request(
            'POST',
            TOKEN_URI,
            data={'grant_type': GRANT_TYPE, 'assertion': assertion},
            headers={'accept': 'application/json'},
            timeout=httpx.Timeout(self._timeout),
        )
        # Never followed, whatever the shared client is set to: the assertion
        # is a credential for an hour and goes to TOKEN_URI alone. A 3xx is
        # an answer with no token, so token_unavailable
        return await read_answer(await client.send(request, stream=True, follow_redirects=False))


#: The flows the proxy runs, one per scope, registered by the egress package.
FLOWS = tuple(GoogleServiceAccount(name) for name in SCOPES)
