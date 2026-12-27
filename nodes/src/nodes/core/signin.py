# =============================================================================
# RocketRide Engine
# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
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
A sign-in connection's access token, as a node holds it.

A node that signs in to Google or Microsoft names a sign-in connection (the ``google`` or ``microsoft`` type).
The server keeps the connection's grant fresh and serves the node the access part alone, in the connection's
``grant`` field::

    {"access_token": "...", "expiry_date": <ms since 1970>, "scope": "a b c", "token_type": "Bearer",
     "hd": "<Google's hosted domain, when it names one>", "email": "<the account, when the grant names it>"}

The node fetches it in ``beginGlobal`` and keeps a :class:`SignIn` on its IGlobal. A call that needs the token reads
:meth:`SignIn.token` with the calling instance's server: when the token expires within :data:`RENEW_BEFORE` seconds
it asks the server again, and the server answers with a token it has refreshed. The refresh token never reaches
the node.
"""

from __future__ import annotations

import datetime as _dt
import json
import threading
import time
from typing import Any, FrozenSet, Mapping, Optional

#: The connection's field that holds the grant
GRANT_FIELD = 'grant'

#: Seconds before its expiry at which a token is asked for again
RENEW_BEFORE = 300


class SignInError(ValueError):
    """A sign-in connection served no usable token: the message says what to do, and quotes no token."""


def _read_grant(type_name: str, fields: Mapping[str, Any]) -> Mapping[str, Any]:
    """
    The served grant, read from the connection's fields.

    Args:
        type_name: The connection's type, for the message.
        fields: The fields the server served.

    Returns:
        The grant as a mapping.

    Raises:
        SignInError: The connection holds no grant, or one that is not a JSON object with an access token.
    """
    text = str(fields.get(GRANT_FIELD) or '').strip()
    if not text:
        raise SignInError(f'The {type_name} connection is not signed in: sign in on the connection screen')
    try:
        grant = json.loads(text)
    except ValueError:
        grant = None
    if not isinstance(grant, Mapping) or not str(grant.get('access_token') or '').strip():
        raise SignInError(f'The {type_name} connection holds no access token: sign in again on the connection screen')
    return grant


def _expiry_seconds(grant: Mapping[str, Any]) -> Optional[float]:
    """The grant's expiry in seconds since 1970, or None when it names none or a value that is no number."""
    value = grant.get('expiry_date')
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value) / 1000.0
    except (TypeError, ValueError):
        return None


class SignIn:
    """
    The access token of one node's sign-in connection, renewed from the server as it nears its expiry.

    Thread safe: a node's tool calls may run in parallel, and only one of them asks the server again.
    """

    def __init__(self, type_name: str, credential: Any) -> None:
        """
        Hold the token the server served.

        Args:
            type_name: The sign-in connection's type (``google``, ``microsoft``), which a renewal asks for.
            credential: What ``server.credentials(type_name)`` answered.

        Raises:
            SignInError: The connection served no usable token.
        """
        self._type = type_name
        self._lock = threading.Lock()
        self._token = ''
        self._expires: Optional[float] = None
        self._scopes: FrozenSet[str] = frozenset()
        self._take(credential)

    def _take(self, credential: Any) -> None:
        """Keep the token, expiry and granted scopes of a served credential."""
        fields = getattr(credential, 'fields', None)
        if fields is None and isinstance(credential, Mapping):
            fields = credential.get('fields')
        grant = _read_grant(self._type, fields or {})
        self._token = str(grant['access_token']).strip()
        self._expires = _expiry_seconds(grant)
        self._scopes = frozenset(part for part in str(grant.get('scope') or '').split() if part)
        self._hosted_domain = str(grant.get('hd') or '').strip().lower()
        self._email = str(grant.get('email') or '').strip()

    @property
    def hosted_domain(self) -> str:
        """The account's Google Workspace domain (the grant's ``hd``), lowercase; empty when it names none."""
        return self._hosted_domain

    @property
    def email(self) -> str:
        """The account's e-mail address, when the grant names it; empty otherwise."""
        return self._email

    @property
    def type(self) -> str:
        """The sign-in connection's type."""
        return self._type

    @property
    def scopes(self) -> FrozenSet[str]:
        """The provider's scopes the grant carries; empty when the grant names none."""
        return self._scopes

    @property
    def expiry(self) -> Optional[_dt.datetime]:
        """The token's expiry as a naive UTC datetime (google-auth's form), or None when it names none."""
        if self._expires is None:
            return None
        return _dt.datetime.fromtimestamp(self._expires, tz=_dt.timezone.utc).replace(tzinfo=None)

    def _expiring(self) -> bool:
        """Whether the held token expires within :data:`RENEW_BEFORE` seconds."""
        return self._expires is not None and self._expires - time.time() < RENEW_BEFORE

    def token(self, server: Any = None) -> str:
        """
        A token to call the provider with: the held one, or one asked for again when it nears its expiry.

        Args:
            server: The calling instance's server (``self.server`` of an IInstance), which carries the call's binding.
                None keeps the held token whatever its expiry: there is nothing to ask.

        Returns:
            The access token.

        Raises:
            SignInError: The server served no usable token.
            rocketlib.CredentialRefused: The server refused (the connection needs signing in again, say).
        """
        with self._lock:
            if server is not None and self._expiring():
                self._take(server.credentials(self._type))
            return self._token
