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
Shared global lifecycle for the Google Workspace tool services.

Each service subpackage (gmail/, sheets/, docs/, calendar/, drive/) subclasses
:class:`GoogleToolGlobalBase`, sets ``SERVICE`` (its :class:`GoogleService`
profile) and ``SPEC_NAME`` (its AccessSpec in ``nodes.core.google_access``),
and inherits the whole beginGlobal / endGlobal lifecycle. Save-time
validation lives in the sibling ``IValidator`` modules. Service-specific
post-build state (e.g. drive's account-domain resolution) hooks in via
:meth:`_after_begin`.

One service per product, whichever way its connection signs in. beginGlobal
fetches the node's Google connection (``self.server.credentials('google')``)
and reads the credential mode it states (``credentialMode``):

- ``user``: the node calls Google as the person who signed in, and keeps the
  connection's access token as a :class:`~nodes.core.signin.SignIn`. A call
  renews the token through its own instance's server (:meth:`renew`) before
  it nears its expiry; the server keeps the grant fresh, and the node never
  holds a refresh token.
- ``serviceAccount``: the node holds no sign-in. It keeps the connection's
  service account key with the Google Workspace user the connection's Act as
  user names (a :class:`~.google_client.ServiceAccount`), which the account
  acts for through domain-wide delegation, or acts as the account itself when
  it names none (Gmail always needs one: a service account has no mailbox).

In both modes the node's access level must be one the connection allows. The
node holds no acting user of its own: the user is the connection's. The
control keeps one discovery service per access tier, built on the first call
that asks for it. The spec bounds the cache (two tiers for most services, six
for Gmail).
"""

from __future__ import annotations

import json
import os
import threading
from typing import Any, Dict, Mapping

from rocketlib import IGlobalBase, warning

from .google_client import GoogleService, ServiceAccount, ThreadTransports, _decode_blob, access_spec, build_service

#: The credential type of the Google connection, whichever way it signs in
GOOGLE_TYPE = 'google'

#: The connection's credential mode that holds a person's Google sign-in (its ``grant``)
USER_MODE = 'user'

#: The connection's credential mode that holds a service account's key (and the user it acts for)
SERVICE_ACCOUNT_MODE = 'serviceAccount'

#: Google's token endpoint, for a connection's key that names none (Google's own key files name it; a hand-edited one
#: may not, and the SDK requires one)
GOOGLE_TOKEN_URI = 'https://oauth2.googleapis.com/token'


class GoogleToolGlobalBase(IGlobalBase):
    """The control's credential and one discovery service per access tier a call has used."""

    SERVICE: GoogleService  # set by each service subclass
    SPEC_NAME: str = ''  # AccessSpec attribute name in nodes.core.google_access
    #: Whether a service account connection must name a user to act for (Gmail: a service account has no mailbox)
    USER_REQUIRED: bool = False

    spec: Any = None
    #: The credential each tier's service is built from: a user connection's SignIn, or a service account
    #: connection's ServiceAccount; held on the instance, from beginGlobal to endGlobal
    credential: Any = None
    #: The connection as the server served it (its mode, and what it allows); held from beginGlobal to endGlobal
    connection: Any = None

    def _after_begin(self, cfg: Mapping) -> None:
        """Hook for service-specific post-build state (default: none)."""

    def _fetch_credential(self) -> Any:
        """
        The control's credential, as the credential mode of its Google connection says.

        The connection is fetched once, and the node's access level must be one it allows, in either mode (the tier
        alone: the gate flags are parameters, which the control's config does not hold). The mode is the one the
        connection states (``credentialMode``); the server serves the node no connection in a mode its service does
        not list.

        Returns:
            The :class:`~nodes.core.signin.SignIn` of a ``user`` connection, or the
            :class:`~.google_client.ServiceAccount` of a ``serviceAccount`` one (:meth:`_service_account`).

        Raises:
            ValueError: No connection could be had (the server's words, and what to do), it states another mode,
                it served no token, or its key does not read or names no user where one is required. Never quotes
                a token or a key.
            rocketlib.CredentialRefused: ``not_allowed``: the connection does not allow the node's access level.
        """
        from nodes.core.google_access import resolve_google_access
        from nodes.core.signin import SignIn

        try:
            self.connection = self.server.credentials(GOOGLE_TYPE)
        except Exception as e:
            raise ValueError(
                f'{self.SERVICE.product} takes a Google connection, and none could be had ({e}); name the '
                "connection in this node's settings, or add one"
            ) from None

        # The node's access level is one the connection allows (a sign-in's granted, a service account's
        # delegated), or the start is refused
        tier = resolve_google_access({self.spec.setting: self.config.get(self.spec.setting)}, self.spec).tier
        self.require_allowed(self.spec.setting, tier)

        mode = self.connection.fields.get('credentialMode')
        if mode == USER_MODE:
            return SignIn(GOOGLE_TYPE, self.connection)
        if mode == SERVICE_ACCOUNT_MODE:
            return self._service_account(self.connection.fields)
        raise ValueError(
            f"{self.SERVICE.product}: the Google connection is neither a person's sign-in nor a service account: "
            'choose a Google connection in one of those credential modes'
        )

    def _service_account(self, fields: Mapping) -> ServiceAccount:
        """
        A service account connection's key, and the user it acts for: the connection's Act as user.

        Args:
            fields: The connection's fields, as the server served them (``serviceAccountKey``, ``actAsUser``).

        Returns:
            The key as JSON text, with Google's token endpoint when it names none, and the user to act for ('' for
            the service account itself).

        Raises:
            ValueError: The connection names no user where one is required, or its key is empty or no JSON key file.
                Never quotes the key.
        """
        user = str(fields.get('actAsUser') or '').strip()
        if self.USER_REQUIRED and not user:
            raise ValueError(
                f'{self.SERVICE.product}: the Google connection is a service account that names no user to act for, '
                "and a service account has no mailbox: set the connection's Act as user to the Google Workspace user "
                'whose mailbox the node acts on'
            )
        text = str(fields.get('serviceAccountKey') or '').strip()
        if not text:
            raise ValueError(f"{self.SERVICE.product}: the Google connection's service account key is empty")
        try:
            info = json.loads(_decode_blob(text))
        except ValueError:
            info = None
        if not isinstance(info, dict):
            # The parser's own message can quote the text it read: the key is never repeated
            raise ValueError(
                f"{self.SERVICE.product}: the Google connection's service account key is not a JSON key file "
                '(paste the whole file, as Google downloads it)'
            )
        # The SDK requires token_uri, which the connection's save check does not: Google's endpoint when it is absent
        if not info.get('token_uri'):
            info['token_uri'] = GOOGLE_TOKEN_URI
        return ServiceAccount(json.dumps(info), user)

    def require_allowed(self, setting: str, value: Any) -> None:
        """
        Refuse a value of a scoped setting the control's connection does not allow.

        Args:
            setting: The scoped setting (the service's access setting).
            value: The value the node would use.

        Raises:
            rocketlib.CredentialRefused: ``not_allowed``, in the server's words naming the connection and the value.
        """
        self.connection.require(setting, value)

    def beginGlobal(self) -> None:
        from depends import depends  # type: ignore

        # The shared requirements.txt lives at the tool_google_workspace/ level.
        depends(os.path.dirname(os.path.realpath(__file__)) + '/requirements.txt')

        # The service's tiers; the services themselves are built per tier on first use,
        # and every request on them goes through this caller's per-thread transports
        self.spec = access_spec(self.SPEC_NAME)
        self._services: Dict[str, Any] = {}
        self._services_lock = threading.Lock()
        self._transports = ThreadTransports()
        self.credential = self._fetch_credential()
        self._after_begin(self.config)

    def renew(self, server: Any) -> None:
        """
        Ask the server again for the sign-in's token when it nears its expiry, through the calling instance's server.

        Args:
            server: The calling instance's ``self.server``, which carries the call's binding.
        """
        token = getattr(self.credential, 'token', None)
        if callable(token):
            token(server)

    def service_for(self, tier: str) -> Any:
        """
        The discovery service scoped to one access tier, built on first use.

        Args:
            tier: A tier of this service's AccessSpec (the call's resolved ``access``).

        Returns:
            The service whose credential carries that tier's scopes.
        """
        with self._services_lock:
            service = self._services.get(tier)
            if service is None:
                service = build_service(self.SERVICE, self.credential, self.spec.scopes[tier])
                self._services[tier] = self._transports.adopt(service)
            return service

    def endGlobal(self) -> None:
        """Close every service this caller built and every per-thread transport its requests used."""
        services, self._services = getattr(self, '_services', None) or {}, {}
        for service in services.values():
            close = getattr(service, 'close', None)
            if callable(close):
                try:
                    close()
                except Exception as e:  # noqa: BLE001 - nothing more can be done with a service that will not close
                    warning(f'{self.SERVICE.product}: a service did not close cleanly: {e}')
        transports, self._transports = getattr(self, '_transports', None), None
        if transports is not None:
            transports.close()
        self.spec = None
        self.credential = None
        self.connection = None
