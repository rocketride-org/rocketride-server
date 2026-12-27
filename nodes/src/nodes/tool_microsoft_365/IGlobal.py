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

One service per package, whichever way it signs in: beginGlobal fetches the
node's one Microsoft 365 connection (``self.server.credentials('microsoft')``)
and branches on the credential mode the connection states
(``credentialMode``). In the ``user`` mode the node calls Graph as the person
who signed in (``/me``) and keeps the access token as a
:class:`~nodes.core.signin.SignIn`, which each call renews through its own
instance's server before it nears its expiry. In the ``app`` mode it acts as
the connection's app registration (its tenant, client and secret) for the one
user the connection names (``/users/<userPrincipalName>``); the node's config
names no user. Which modes a node takes is its services file's
``credentialModes`` (Excel: ``user`` alone), which the server holds the
connection to. In either mode the connection must allow the node's access
tier. The access tier and the gate flags (allowHardDelete,
allowPublicSharing) are the control's configuration, resolved once here into
``access``, so a call cannot raise the tier or turn a gate on: every call of
the control is held to the same tier and gates.
"""

from __future__ import annotations

import os
from typing import Any, Mapping

from rocketlib import IGlobalBase

from .graph_client import GraphService, SignedInAuth, acting_user, app_auth

#: The credential type of the Microsoft 365 connection
CREDENTIAL_TYPE = 'microsoft'

#: The connection's credential mode in which a person signed in (its ``grant``)
USER_MODE = 'user'

#: The connection's credential mode in which an app registration acts for one user
APP_MODE = 'app'


class MicrosoftToolGlobalBase(IGlobalBase):
    """The control's Graph auth for one Microsoft 365 service, and its AccessSpec."""

    SERVICE: GraphService  # set by each service subclass
    SPEC_NAME: str = ''  # AccessSpec attribute name in nodes.core.microsoft_access

    auth: Any = None
    spec: Any = None
    cfg: Any = None
    #: The sign-in's SignIn in the connection's user mode: None in its app mode, and before the start
    signin: Any = None
    #: The user an app-mode control acts for (the connection's userPrincipalName, as ``acting_user`` reads it);
    #: empty in the user mode, and before the start
    acting: str = ''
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
        """Whether this control calls Graph as the person who signed in (the connection's user mode), not as an app."""
        return self.signin is not None

    def _connect(self) -> None:
        """
        Fetch the node's Microsoft 365 connection, once, and hold it.

        Raises:
            ValueError: No connection could be had, in the server's words (a connection in a mode this node
                does not take is refused by the server here).
        """
        try:
            self.connection = self.server.credentials(CREDENTIAL_TYPE)
        except Exception as e:
            raise ValueError(
                f'{self.SERVICE.product} signs in with a Microsoft 365 connection, and none could be had ({e}); '
                "name the connection in this node's settings, or add one on the connection screen"
            ) from None

    def _sign_in(self) -> None:
        """
        Hold the token of the connection's sign-in (its user mode).

        Raises:
            ValueError: The connection served no token. Never quotes one.
        """
        from nodes.core.signin import SignIn

        self.signin = SignIn(CREDENTIAL_TYPE, self.connection)
        self.auth = SignedInAuth(self.signin)

    def _act_as_app(self) -> None:
        """
        Act as the connection's app registration (its app mode), for the one user the connection names.

        Every Graph call of every Microsoft 365 service in this mode targets one user's mailbox,
        calendar or OneDrive (``/users/<name>``), so a connection that names no user is refused here,
        at the start, rather than on the first call.

        Raises:
            ValueError: The connection names no user to act as, a name no user has, or holds no app registration.
        """
        fields = self.connection.fields
        # The name read here is the name the Graph path is built from (acting_user: the same stripping, the same
        # refusals), so a name can never be checked in one form and sent in another
        upn = acting_user(fields.get('userPrincipalName'))
        if not upn:
            raise ValueError(
                f'{self.SERVICE.product} acts for one user (its Graph calls target /users/<name>), and the '
                f"Microsoft 365 connection '{self.connection.name}' is an app registration that names no user to "
                'act as: give the connection its Act as user (the user principal name the app acts for)'
            )
        self.acting = upn
        # The connection's fields alone: the config is not unpacked into the auth
        self.auth = app_auth(self.SERVICE, fields)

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

        # The shared requirements.txt lives at the tool_microsoft_365/ level.
        depends(os.path.dirname(os.path.realpath(__file__)) + '/requirements.txt')

        cfg = self.config
        self.spec = self._spec()
        self.cfg = cfg

        # The access tier and the gate flags are the node's settings, not params: a call cannot raise
        # the tier or turn on hard delete or public sharing. Resolved before any credential is fetched,
        # so a tier the service does not offer fails the start first
        self.access = self._resolve_access(cfg)

        self._connect()
        # The node's access level is one the connection allows, in either mode, or the start is refused
        self.require_allowed(self.spec.setting, self.access.tier)
        # The connection states how it reaches Graph; the server has already refused a mode this node does not take
        mode = self.connection.fields.get('credentialMode')
        if mode == USER_MODE:
            self._sign_in()
        elif mode == APP_MODE:
            self._act_as_app()
        else:
            raise ValueError(
                f"{self.SERVICE.product}: the Microsoft 365 connection '{self.connection.name}' states no credential "
                f'mode this node knows ({USER_MODE} or {APP_MODE}); edit the connection and choose how it signs in'
            )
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
        self.acting = ''
        self.connection = None
        self.access = None
