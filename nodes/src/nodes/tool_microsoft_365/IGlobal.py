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
modules. Unlike the Google Workspace base, there is no discovery-service build
here - Graph is plain REST, so ``build_auth`` returns a :class:`GraphAuth`
credential object rather than a service handle. Service-specific post-build
state hooks in via :meth:`_after_begin`.

The credential (``authType`` and its branch) is the control's. The app
(``service``) mode fetches the app's tenant, client and secret from the node's
Microsoft 365 users connection when the pipeline starts. The ``user`` mode
signs in as before and asks for no connection. The access
tier and the gate flags (allowHardDelete, allowPublicSharing) are the
control's configuration too, resolved once here into ``access``, so a call
cannot raise the tier or turn a gate on: every call of the control is held to
the same tier and gates.
"""

from __future__ import annotations

import os
from typing import Any, Mapping

from rocketlib import IGlobalBase

from .graph_client import GraphService, acting_user, build_auth

#: The tier an absent, None or blank access setting resolves to: every service offers it, and it writes nothing
_FAIL_SAFE_TIER = 'readonly'


class MicrosoftToolGlobalBase(IGlobalBase):
    """The control's Graph auth for one Microsoft 365 service, and its AccessSpec."""

    SERVICE: GraphService  # set by each service subclass
    SPEC_NAME: str = ''  # AccessSpec attribute name in nodes.core.microsoft_access

    auth: Any = None
    spec: Any = None
    cfg: Any = None
    #: The access tier and gate flags every call of the control is held to (the node's settings), as
    #: ``resolve_microsoft_access`` resolves them; None before the start, so no call is admitted by it
    access: Any = None
    #: The users the app mode's Microsoft 365 users connection lists (its scopes); empty in the user mode,
    #: and before the start, so nothing a call names is admitted by it
    users: tuple = ()

    def _spec(self):
        """Resolve this service's AccessSpec (deferred: engine-path import)."""
        from nodes.core import microsoft_access

        return getattr(microsoft_access, self.SPEC_NAME)

    def _after_begin(self, cfg: Mapping) -> None:
        """Hook for service-specific post-build state (default: none)."""

    def _resolve_access(self, cfg: Mapping) -> Any:
        """Resolve the control's access tier and gate flags from its configuration.

        Fail safe: a gate is on only when the configuration holds an explicit
        true; an absent or None gate is off, whatever the schema's default says.
        An absent, None or blank tier is the read-only one.

        Args:
            cfg: The control's configuration.

        Returns:
            The resolved ``MicrosoftAccess`` (tier, scopes, write capability, gate flags).

        Raises:
            ValueError: The access setting names no tier this service offers; the message names
                the setting, not its value.
        """
        # deferred: an engine-path import
        from nodes.core.microsoft_access import MicrosoftAccessError, resolve_microsoft_access

        tier = cfg.get('access')
        if tier is None or (isinstance(tier, str) and not tier.strip()):
            tier = _FAIL_SAFE_TIER
        stored = {'access': tier, **{name: cfg.get(name) is True for name in self.spec.flags}}
        try:
            return resolve_microsoft_access(stored, self.spec)
        except MicrosoftAccessError:
            raise ValueError('The access setting names no access level this service offers') from None

    def beginGlobal(self) -> None:
        from depends import depends  # type: ignore

        # The shared requirements.txt lives at the tool_microsoft_365/ level.
        depends(os.path.dirname(os.path.realpath(__file__)) + '/requirements.txt')

        # The resolved view holds the active authType branch flattened beside the
        # access tier and the gate flags (allowPublicSharing, allowHardDelete).
        cfg = self.config
        self.spec = self._spec()
        self.cfg = cfg

        # The access tier and the gate flags are the node's settings, not params: a call cannot raise
        # the tier or turn on hard delete or public sharing. Resolved before any credential is fetched,
        # so a tier the service does not offer fails the start first
        self.access = self._resolve_access(cfg)

        if cfg['authType'] == 'user':
            self.auth = build_auth(self.SERVICE, cfg['authType'], cfg)
        else:
            # The app mode: the tenant, client and secret are its Microsoft 365 users connection's
            # deferred: an engine-path import
            from ai.common.scopes import scopes_admit

            creds = self.server.credentials('microsoft_users')
            # The connection lists the users the app may act as: the node's acting user must be one.
            # Read by the one rule every type's list is read by, so a list of "*" or "*@example.com"
            # admits as the server would admit it.
            #
            # The name CHECKED here is the name the Graph path is built from (acting_user: the same
            # stripping, the same refusals), so a name can never be admitted in one form and sent in
            # another. Without that, a list of "*@example.com" would admit
            # "victim@example-other.com#@example.com" and the path, cut at the "#", would reach a
            # user the list does not cover. A name the node does not give is refused here too.
            upn = acting_user(cfg)
            users = tuple(creds.fields.get('scopes') or ())
            if not upn or not scopes_admit(users, upn):
                raise ValueError("The Microsoft 365 users connection does not list this node's acting user")
            # The connection's fields alone: the config is not unpacked into the auth.
            # The app branch of build_auth reads the tenant, the client and its secret, which are
            # all the connection's; the acting user is checked above and is not part of the auth.
            self.auth = build_auth(self.SERVICE, cfg['authType'], creds.fields)
        self._after_begin(cfg)

    def endGlobal(self) -> None:
        self.auth = None
        self.spec = None
        self.cfg = None
        self.access = None
