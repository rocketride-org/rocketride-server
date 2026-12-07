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
    """
    The control's PostgreSQL stores.

    The node holds no address, user or password: its service declares a
    ``postgres`` credential, so the server resolves the connection its
    caller's levels chose, and each store logs in through the egress proxy's
    login lane (``self.server.db_connect``), where the proxy logs in to
    PostgreSQL with the connection's own user and password.
    """

    serverName: str = 'postgres'

    def _open_store(self, logical_type: str, config: Mapping, bag: Dict[str, Any], client: Any = None):
        """
        Return the driver's Store on the control's connection, imported lazily so the validator path never loads the driver.

        Args:
            logical_type: The service's logical type.
            config: The call's settings.
            bag: The endpoint's bag.

        Returns:
            The store.
        """
        from .postgres import Store

        return Store(logical_type, config, bag, self.server)
