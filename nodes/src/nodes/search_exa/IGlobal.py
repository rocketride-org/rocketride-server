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

"""Exa search global state."""

from __future__ import annotations

import os

from rocketlib import IGlobalBase

from .exa_search import ExaSearch


class IGlobal(IGlobalBase):
    """Shared Exa backend for the node.

    Contract:
        - ``beginGlobal()`` runs when the node is opened for execution, fetches
          the node's ``exa`` connection and creates the shared ``ExaSearch``
          backend from its key.
        - ``endGlobal()`` runs during teardown, closes the backend's HTTP
          client and releases the shared state.
    """

    search: ExaSearch | None = None

    def beginGlobal(self) -> None:
        """Install the dependencies, fetch the node's Exa connection and create the shared backend from its key."""
        from depends import depends  # type: ignore

        requirements = os.path.dirname(os.path.realpath(__file__)) + '/requirements.txt'
        depends(requirements)

        # The node's connection: the key comes from its fields
        creds = self.server.credentials('exa')

        self.search = ExaSearch(
            self.config.node.provider, self.config, self.IEndpoint.endpoint.bag, creds.fields['apikey']
        )

    def endGlobal(self) -> None:
        """Close this control's Exa backend and let it go."""
        search, self.search = self.search, None
        if search is not None:
            search.close()
