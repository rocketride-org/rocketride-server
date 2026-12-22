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
Shared save-time validation for the Google Workspace tool services.

Each service subpackage subclasses :class:`GoogleToolValidatorBase` in its
own ``IValidator.py``, sets ``SERVICE`` and ``SPEC_NAME``, and inherits the
whole check. The engine imports only this module in CONFIG mode, so it stays
import-light: the schema check is the resolver (``self.config``), the
semantic check resolves the access tier and the gate flags. The node holds no
credential: its Google connection is checked by the server, when a pipeline
is validated and when it starts.
"""

from __future__ import annotations

from rocketlib import IValidatorBase, warning

from .google_client import GoogleService, access_spec


class GoogleToolValidatorBase(IValidatorBase):
    """Access tier and gate flag check for one Workspace service."""

    SERVICE: GoogleService  # set by each service subclass
    SPEC_NAME: str = ''  # AccessSpec attribute name in nodes.core.google_access

    def validateConfig(self, syntaxOnly: bool = False) -> None:
        """
        Validate the stored config and, unless ``syntaxOnly``, its access tier and gate flags.

        Args:
            syntaxOnly (bool): True checks the shape only.

        Raises:
            ConfigError: The stored configuration does not fit the schema.
        """
        self.config
        if syntaxOnly:
            return
        cfg = self._resolved()
        try:
            from nodes.core.google_access import resolve_google_access

            # Surfaces tier/flag misconfig (unknown tier, non-bool flag) as a warning.
            resolve_google_access(cfg, access_spec(self.SPEC_NAME))
        except Exception as e:
            warning(str(e))
