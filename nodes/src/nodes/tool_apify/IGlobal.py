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
Apify tool node - global (shared) state.

Creates the control's ApifyClient from the token of the node's Apify
connection. Tool logic lives on IInstance via @tool_function, and so do the
run bounds (max items, run timeout, max cost): they are per-call parameters
the instance reads from ``self.settings``.
"""

from __future__ import annotations

import os

from rocketlib import IGlobalBase

from depends import depends

# apify_client is imported at module scope, so the requirements are installed
# before that happens. This module is only imported on the run path (config mode
# imports the validator alone), so the install never runs while a user is merely
# opening the node's settings panel.
depends(os.path.dirname(os.path.realpath(__file__)) + '/requirements.txt')

from apify_client import ApifyClient


class IGlobal(IGlobalBase):
    """Global state for tool_apify: the control's ApifyClient on the token of its ``apify`` connection."""

    client: ApifyClient | None = None

    def beginGlobal(self) -> None:
        """Fetch the node's Apify connection and build the control's ApifyClient from its token."""
        creds = self.server.credentials('apify')
        self.client = ApifyClient(token=creds.fields['apikey'])

    def endGlobal(self) -> None:
        """Close the client's transport and let the client go."""
        client, self.client = self.client, None
        if client is not None:
            client.http_client.close()
