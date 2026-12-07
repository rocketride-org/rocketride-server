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
    """The Milvus client of one caller, built from the node's ``milvus`` connection, and the stores on it."""

    serverName: str = 'milvus'

    CREDENTIAL_TYPE = 'milvus'

    def _build_client(self, creds: Any) -> Any:
        """Build the Milvus client from the connection's URL and its token if it has one."""
        from .milvus import DEFAULT_TIMEOUT, MilvusClient, connect_failure

        token = str(creds.fields.get('apikey') or '')
        try:
            return MilvusClient(uri=creds.fields['url'], token=token, timeout=DEFAULT_TIMEOUT)
        except Exception as e:
            # Not chained: pymilvus's own error can quote the connection settings, its token among them
            raise Exception(connect_failure(e, token)) from None

    def _open_store(self, logical_type: str, config: Mapping, bag: Dict[str, Any], client: Any = None):
        """Return the driver's Store on the caller's client."""
        from .milvus import Store

        return Store(logical_type, config, bag, client)
