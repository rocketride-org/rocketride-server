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
    """The Data API database of one caller, opened on the node's ``astra`` connection, and the stores on it."""

    serverName: str = 'astra'

    CREDENTIAL_TYPE = 'astra'

    # Its connection lists the collections it may reach, and a call names one
    CREDENTIAL_TARGET = 'collection'

    def _build_client(self, creds: Any) -> Any:
        """Open the database handle from the connection's endpoint and application token; astrapy sends nothing for it."""
        from ai.common.utils import clients_ignore_the_environment, refuse_key_in_clear
        from astrapy import DataAPIClient
        from astrapy.utils import api_commander

        url = creds.fields['url']
        token = creds.fields['applicationToken']
        if token:
            # Checked here, whatever astrapy itself allows: every Data API request carries the token, and one
            # crossing a network unencrypted is refused, a Data API server on this machine excepted
            refuse_key_in_clear(url, sender='This Astra DB connection', secret='its application token')

        # Before the first handle is made: astrapy builds the HTTP clients itself, one per handle
        clients_ignore_the_environment(api_commander)
        return DataAPIClient().get_database(url, token=token)

    def _close_client(self, client: Any) -> None:
        """Close the database handle's HTTP client, after its stores closed theirs; a client that fails to close is let go."""
        from .astra_db import close_handle

        try:
            close_handle(client)
        except Exception as e:  # noqa: BLE001 - nothing more can be done with a client that will not close
            from rocketlib import warning

            warning(f'A vector store client did not close cleanly: {e}')

    def _open_store(self, logical_type: str, config: Mapping, bag: Dict[str, Any], client: Any = None):
        """Return the driver's Store on the caller's database handle."""
        from .astra_db import Store

        return Store(logical_type, config, bag, client)
