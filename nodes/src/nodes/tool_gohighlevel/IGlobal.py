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
GoHighLevel tool node - global (shared) state.

Holds the control's session on the node's GoHighLevel connection and the location id
the connection's token is scoped to (a field of the node's). The read-only flag, the
published tool groups and the raw-request switch are each call's settings
(``GoHighLevelToolsBase._options``).
"""

from __future__ import annotations

from typing import Any

import requests

from rocketlib import IGlobalBase

#: GoHighLevel's v2 API
GOHIGHLEVEL_API = 'https://services.leadconnectorhq.com'


class IGlobal(IGlobalBase):
    """Global state for tool_gohighlevel: the session on the token of the node's ``gohighlevel`` connection."""

    #: The control's ``requests`` session, carrying the connection's Private Integration Token.
    session: Any = None

    #: GoHighLevel's API, under which every path is addressed.
    base_url: str = ''

    location_id: str = ''

    def beginGlobal(self) -> None:
        """Read the location id, then build the control's session on the node's connection.

        The schema requires the location id (the token is opaque, so the location cannot
        be derived from it, and without a location id GoHighLevel answers 403 with a
        message that blames the token). The tool surface and the write gate are each
        call's settings, read by the instance.

        Raises:
            Exception: If the location id is blank after stripping.
        """
        from depends import load_depends

        load_depends(__file__)

        self.location_id = str(self.config.locationId or '').strip()
        if not self.location_id:
            raise Exception(
                "tool_gohighlevel: locationId is required (the sub-account the connection's token is scoped to)"
            )

        creds = self.server.credentials('gohighlevel')
        self.base_url = GOHIGHLEVEL_API
        # deferred: an engine-path import; the session this caller shares keeps no cookies
        from ai.common.utils import cookies_refused

        self.session = requests.Session()
        # The session reads nothing from the environment: a .netrc entry would replace the connection's token, and
        # the address the key goes to and the roots it trusts are the node's and its connection's alone
        self.session.trust_env = False
        # One session for every request of this caller, so a cookie the provider set on the first
        # would ride on all of them: its own store is given the policy that keeps none
        self.session.cookies.set_policy(cookies_refused())
        self.session.headers['Authorization'] = f'Bearer {creds.fields["apikey"]}'

    def endGlobal(self) -> None:
        """Close the control's session and let it go."""
        session, self.session = self.session, None
        self.base_url = ''
        self.location_id = ''
        if session is not None:
            session.close()
