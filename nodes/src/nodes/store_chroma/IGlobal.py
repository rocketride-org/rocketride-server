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

# ------------------------------------------------------------------------------
# This class controls the data shared between all threads for the task
# ------------------------------------------------------------------------------
from typing import Any, Dict, Mapping

from ai.common.store import StoreGlobalBase


class IGlobal(StoreGlobalBase):
    """The Chroma client of one caller, built from the node's ``chroma`` connection, and the stores on it."""

    serverName: str = 'chroma'

    CREDENTIAL_TYPE = 'chroma'

    # Its service scopes the tenant and the database, both of which the node names (or takes from its
    # connection when the connection allows exactly one)
    SCOPED_SETTINGS = ('tenant', 'database')

    def _build_client(self, creds: Any) -> Any:
        """Open the Chroma client on the connection's URL and token, for the node's tenant and database.

        The tenant and the database are the ones the node names, or the
        connection's one each when the node names none, both checked against
        the connection before this is called (``scoped``). Opening asks Chroma
        for its identity, the tenant and the database, so a Chroma that cannot
        be reached fails the pipeline's start.
        """
        from .client import connect

        return connect(creds, self.scoped['tenant'], self.scoped['database'])

    def _open_store(self, logical_type: str, config: Mapping, bag: Dict[str, Any], client: Any = None):
        """Return the driver's Store on the caller's client."""
        from .chroma import Store

        return Store(logical_type, config, bag, client)
