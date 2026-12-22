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

Two services share each package. The sign-in service (``tool_docs``) calls
Google as the person who signed in: beginGlobal fetches its Google sign-in
connection (``self.server.credentials('google')``) and keeps its access
token as a :class:`~nodes.core.signin.SignIn`. A call renews the token
through its own instance's server (:meth:`renew`) before it nears its
expiry; the server keeps the grant fresh, and the node never holds a
refresh token. The (app) service (``tool_docs_app``) holds no sign-in:
beginGlobal fetches its Google Cloud connection, a service account's key,
and keeps it with the Google Workspace user the node's Act as user names
(a :class:`~.google_client.ServiceAccount`), which the account acts for
through domain-wide delegation, or acts as the account itself when it names
none. The control keeps one discovery service per access tier, built on the
first call that asks for it. The spec bounds the cache (two tiers for most
services, six for Gmail).
"""

from __future__ import annotations

import json
import os
import threading
from typing import Any, Dict, Mapping

from rocketlib import IGlobalBase, warning

from .google_client import GoogleService, ServiceAccount, ThreadTransports, _decode_blob, access_spec, build_service

#: The credential type of a Google sign-in connection
SIGN_IN_TYPE = 'google'

#: The credential type of the (app) services' connection: a Google Cloud service account's key
APP_TYPE = 'google_cloud'

#: The end of an (app) service's provider name (``tool_docs_app``)
APP_PROVIDER = '_app'

#: Google's token endpoint, for a connection's key that names none (Google's own key files name it; a hand-edited one
#: may not, and the SDK requires one)
GOOGLE_TOKEN_URI = 'https://oauth2.googleapis.com/token'


class GoogleToolGlobalBase(IGlobalBase):
    """The control's credential and one discovery service per access tier a call has used."""

    SERVICE: GoogleService  # set by each service subclass
    SPEC_NAME: str = ''  # AccessSpec attribute name in nodes.core.google_access
    #: Whether the (app) service must name a user to act for (Gmail: a service account has no mailbox)
    USER_REQUIRED: bool = False

    spec: Any = None
    #: The credential each tier's service is built from: the sign-in connection's SignIn, or an (app) service's
    #: ServiceAccount; held on the instance, from beginGlobal to endGlobal
    credential: Any = None
    #: The connection as the server served it (what it allows among it); held from beginGlobal to endGlobal
    connection: Any = None

    def _after_begin(self, cfg: Mapping) -> None:
        """Hook for service-specific post-build state (default: none)."""

    def _is_app(self) -> bool:
        """Whether this control is an (app) service, read from its provider."""
        provider = str(getattr(getattr(self.config, 'node', None), 'provider', '') or '')
        return provider.endswith(APP_PROVIDER)

    def _fetch_credential(self) -> Any:
        """
        The control's credential: the (app) service's service account, or the sign-in connection's token.

        Returns:
            The :class:`~.google_client.ServiceAccount` (:meth:`_fetch_service_account`), or the
            :class:`~nodes.core.signin.SignIn`.

        Raises:
            ValueError: No connection could be had (the server's words), it served no token, or its key does not
                read. Never quotes one.
        """
        if self._is_app():
            return self._fetch_service_account()
        return self._fetch_sign_in()

    def _fetch_service_account(self) -> ServiceAccount:
        """
        The Google Cloud connection's service account key, fetched for this control, and the user it acts for.

        Returns:
            The key as JSON text, with Google's token endpoint when it names none, and the node's Act as user.

        Raises:
            ValueError: The node names no user where one is required, no connection could be had (the server's words,
                and what to do), or its key is empty or no JSON key file. Never quotes the key.
        """
        user = str(self.config.get('actAsUser') or '').strip()
        if self.USER_REQUIRED and not user:
            raise ValueError(
                f'{self.SERVICE.product} (app): Act as user is required: the email address of the Google Workspace '
                'user whose data the node acts on'
            )
        try:
            fields = self.server.credentials(APP_TYPE).fields
        except Exception as e:
            raise ValueError(
                f'{self.SERVICE.product} (app) signs in with a Google Cloud connection, and none could be had ({e}); '
                "name the connection in this node's settings, or add one"
            ) from None
        text = str(fields.get('serviceAccountKey') or '').strip()
        if not text:
            raise ValueError(f"{self.SERVICE.product}: the Google Cloud connection's service account key is empty")
        try:
            info = json.loads(_decode_blob(text))
        except ValueError:
            info = None
        if not isinstance(info, dict):
            # The parser's own message can quote the text it read: the key is never repeated
            raise ValueError(
                f"{self.SERVICE.product}: the Google Cloud connection's service account key is not a JSON key file "
                '(paste the whole file, as Google downloads it)'
            )
        # The SDK requires token_uri, which the connection's save check does not: Google's endpoint when it is absent
        if not info.get('token_uri'):
            info['token_uri'] = GOOGLE_TOKEN_URI
        return ServiceAccount(json.dumps(info), user)

    def _fetch_sign_in(self) -> Any:
        """
        The control's Google sign-in connection's token, fetched from the server.

        Returns:
            The :class:`~nodes.core.signin.SignIn`.

        Raises:
            ValueError: No connection could be had (the server's words), or it served no token. Never quotes one.
        """
        from nodes.core.google_access import resolve_google_access
        from nodes.core.signin import SignIn

        try:
            self.connection = self.server.credentials(SIGN_IN_TYPE)
        except Exception as e:
            raise ValueError(
                f'{self.SERVICE.product} signs in with a Google connection, and none could be had ({e}); name the '
                "connection in this node's settings, or sign in to add one"
            ) from None
        # The node's access level is one the connection allows (its sign-in granted), or the start is refused
        # (the tier alone: the gate flags are parameters, which the control's config does not hold)
        tier = resolve_google_access({self.spec.setting: self.config.get(self.spec.setting)}, self.spec).tier
        self.require_allowed(self.spec.setting, tier)
        return SignIn(SIGN_IN_TYPE, self.connection)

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
