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

from .IValidator import auth_refusal


class IGlobal(StoreGlobalBase):
    serverName: str = 'atlas'
    # The connection string carries the user name and password.
    credential_fields = ('host',)

    def _build_client(self, creds: Any) -> Any:
        """
        Build the caller's one MongoClient from the node's connection string; the base closes it at the end.

        Raises:
            ValueError: The string names a sign-in that would use the engine's own identity or files
                (``IValidator.auth_refusal``); no client is built.
        """
        uri = (self.config['host'] or '').strip()
        # Refused before pymongo reads the string: pymongo would fetch what the engine holds and send it to the
        # server the string names
        refusal = auth_refusal(uri)
        if refusal:
            raise ValueError(refusal)

        from .atlas import MongoClient

        return MongoClient(uri)

    def _open_store(self, logical_type: str, config: Mapping, bag: Dict[str, Any], client: Any = None):
        """Return the driver's Store on the caller's client, imported lazily so the validator path never loads the driver."""
        from .atlas import Store

        return Store(logical_type, config, bag, client)
