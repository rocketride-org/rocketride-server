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

The credential (``authType`` and its branch) is the control's. The access
tier and the gate flags are per-call parameters: a service-account token is
minted per scope set, so the control keeps one discovery service per tier,
built on the first call that asks for it. The spec bounds the cache (two
tiers for most services, six for Gmail).
"""

from __future__ import annotations

import os
import threading
from typing import Any, Dict, Mapping, Tuple

from rocketlib import IGlobalBase, warning

from .google_client import GoogleService, ThreadTransports, access_spec, build_service


class GoogleToolGlobalBase(IGlobalBase):
    """The control's credential and one discovery service per access tier a call has used."""

    SERVICE: GoogleService  # set by each service subclass
    SPEC_NAME: str = ''  # AccessSpec attribute name in nodes.core.google_access

    spec: Any = None

    def _after_begin(self, cfg: Mapping) -> None:
        """Hook for service-specific post-build state (default: none)."""

    def _credential(self, cfg: Mapping) -> Tuple[str, Mapping]:
        """
        The auth type and the settings a service is built from: the control's own config (the default).

        A service whose credential can come from elsewhere (Sheets, from its connection) overrides this;
        the other services build from their own settings, as before.

        Args:
            cfg: The control's resolved config.

        Returns:
            ``(auth type, settings)`` for :func:`build_service`.
        """
        return cfg['authType'], cfg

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
        self._after_begin(self.config)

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
                auth_type, cfg = self._credential(self.config)
                service = build_service(self.SERVICE, auth_type, cfg, self.spec.scopes[tier])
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
