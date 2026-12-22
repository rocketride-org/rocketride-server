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
Shared global lifecycle for the Microsoft 365 tool services.

Each service subpackage (excel/, word/, onedrive/, outlook mail/, outlook
calendar/) subclasses :class:`MicrosoftToolGlobalBase`, sets ``SERVICE`` (its
:class:`GraphService` profile) and ``SPEC_NAME`` (its AccessSpec in
``nodes.core.microsoft_access``), and inherits the whole beginGlobal /
endGlobal lifecycle. Save-time validation lives in the sibling ``IValidator``
modules. Graph is plain REST, so the control holds a :class:`GraphAuth`
rather than a service handle. Service-specific post-build state hooks in via
:meth:`_after_begin`.

Two services share each package but excel/, which has the sign-in service
only. The sign-in service (``tool_word``) calls Graph as the person who
signed in: beginGlobal fetches its Microsoft 365
connection (``self.server.credentials('microsoft')``) and keeps its access
token as a :class:`~nodes.core.signin.SignIn`, which each call renews through
its own instance's server before it nears its expiry. The ``(app)`` service
(``tool_word_app``) acts as an app: beginGlobal fetches the tenant, client and
secret of its Microsoft 365 users connection and checks the node's acting user
against the users that connection allows. The access tier and the gate flags
(allowHardDelete, allowPublicSharing) are the control's configuration,
resolved once here into ``access``, so a call cannot raise the tier or turn a
gate on: every call of the control is held to the same tier and gates.
"""

from __future__ import annotations

import os
from typing import Any, Mapping

from rocketlib import IGlobalBase

from .graph_client import GraphService, SignedInAuth, acting_user, app_auth

#: The credential type of a Microsoft 365 sign-in connection
SIGN_IN_TYPE = 'microsoft'

#: The credential type of the (app) services' connection
APP_TYPE = 'microsoft_users'

#: The end of an (app) service's provider name (``tool_word_app``)
APP_PROVIDER = '_app'


class MicrosoftToolGlobalBase(IGlobalBase):
    """The control's Graph auth for one Microsoft 365 service, and its AccessSpec."""

    SERVICE: GraphService  # set by each service subclass
    SPEC_NAME: str = ''  # AccessSpec attribute name in nodes.core.microsoft_access

    auth: Any = None
    spec: Any = None
    cfg: Any = None
    #: The sign-in service's SignIn: None for an (app) service, and before the start
    signin: Any = None
    #: The connection as the server served it (what it allows among it); held from beginGlobal to endGlobal
    connection: Any = None
    #: The access tier and gate flags every call of the control is held to (the node's settings), as
    #: ``resolve_control_access`` resolves them; None before the start, so no call is admitted by it
    access: Any = None

    def _spec(self):
        """Resolve this service's AccessSpec (deferred: engine-path import)."""
        from nodes.core import microsoft_access

        return getattr(microsoft_access, self.SPEC_NAME)

    def _after_begin(self, cfg: Mapping) -> None:
        """Hook for service-specific post-build state (default: none)."""

    def _resolve_access(self, cfg: Mapping) -> Any:
        """Resolve the control's access tier and gate flags from its configuration.

        The save-time check resolves it the same way (``resolve_control_access``): a gate is on
        only for an explicit true, an absent, None or blank tier is the read-only one, and a tier
        that is not a string is refused.

        Args:
            cfg: The control's configuration.

        Returns:
            The resolved ``MicrosoftAccess`` (tier, scopes, write capability, gate flags).

        Raises:
            ValueError: The access setting is not a tier this service offers; the message names
                the setting, not its value.
        """
        # deferred: an engine-path import
        from nodes.core.microsoft_access import MicrosoftAccessError, resolve_control_access

        try:
            return resolve_control_access(cfg, self.spec)
        except MicrosoftAccessError as error:
            raise ValueError(str(error)) from None

    @property
    def signed_in(self) -> bool:
        """Whether this control calls Graph as the person who signed in (a sign-in service), not as an app."""
        return self.signin is not None

    def _is_app(self) -> bool:
        """Whether this control is an (app) service, read from its provider."""
        provider = str(getattr(getattr(self.config, 'node', None), 'provider', '') or '')
        return provider.endswith(APP_PROVIDER)

    def _sign_in(self) -> None:
        """
        Fetch the Microsoft 365 sign-in connection and hold its token.

        Raises:
            ValueError: No connection could be had (the server's words), or it served no token. Never quotes one.
        """
        from nodes.core.signin import SignIn

        try:
            self.connection = self.server.credentials(SIGN_IN_TYPE)
        except Exception as e:
            raise ValueError(
                f'{self.SERVICE.product} signs in with a Microsoft 365 connection, and none could be had ({e}); '
                "name the connection in this node's settings, or sign in to add one"
            ) from None
        # The node's access level is one the connection allows (its sign-in granted), or the start is refused
        self.require_allowed(self.spec.setting, self.access.tier)
        self.signin = SignIn(SIGN_IN_TYPE, self.connection)
        self.auth = SignedInAuth(self.signin)

    def _act_as_app(self, cfg: Mapping) -> None:
        """
        Fetch the Microsoft 365 users connection and sign in as its app, for an acting user it allows.

        Args:
            cfg: The control's resolved config.

        Raises:
            ValueError: The node names no acting user, or the connection holds no app registration.
            rocketlib.CredentialRefused: The connection does not allow the acting user (``not_allowed``).
        """
        self.connection = self.server.credentials(APP_TYPE)
        # The name CHECKED here is the name the Graph path is built from (acting_user: the same stripping,
        # the same refusals), so a name can never be admitted in one form and sent in another. Without
        # that, a pattern of "*@example.com" would admit "victim@example-other.com#@example.com" and the
        # path, cut at the "#", would reach a user the connection does not allow. A name the node does
        # not give is refused here too.
        upn = acting_user(cfg)
        if not upn:
            raise ValueError(f'{self.SERVICE.product}: Acting User (userPrincipalName) is required')
        self.require_allowed('userPrincipalName', upn)
        # The connection's fields alone: the config is not unpacked into the auth
        self.auth = app_auth(self.SERVICE, self.connection.fields)

    def require_allowed(self, setting: str, value: Any) -> None:
        """
        Refuse a value of a scoped setting the control's connection does not allow.

        Args:
            setting: The scoped setting (the service's access setting, or an (app) service's acting user).
            value: The value the node would use.

        Raises:
            rocketlib.CredentialRefused: ``not_allowed``, in the server's words naming the connection and the value.
        """
        self.connection.require(setting, value)

    def beginGlobal(self) -> None:
        from depends import depends  # type: ignore

        # The shared requirements.txt lives at the tool_microsoft_365/ level.
        depends(os.path.dirname(os.path.realpath(__file__)) + '/requirements.txt')

        cfg = self.config
        self.spec = self._spec()
        self.cfg = cfg

        # The access tier and the gate flags are the node's settings, not params: a call cannot raise
        # the tier or turn on hard delete or public sharing. Resolved before any credential is fetched,
        # so a tier the service does not offer fails the start first
        self.access = self._resolve_access(cfg)

        if self._is_app():
            self._act_as_app(cfg)
        else:
            self._sign_in()
        self._after_begin(cfg)

    def renew(self, server: Any) -> None:
        """
        Ask the server again for the sign-in's token when it nears its expiry, through the calling instance's server.

        Args:
            server: The calling instance's ``self.server``, which carries the call's binding.
        """
        if self.signin is not None:
            self.signin.token(server)

    def endGlobal(self) -> None:
        self.auth = None
        self.spec = None
        self.cfg = None
        self.signin = None
        self.connection = None
        self.access = None
