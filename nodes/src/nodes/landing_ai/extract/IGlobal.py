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

import httpx
from rocketlib import IGlobalBase, debug

from ..landing_ai_base import api_base, ensure_dependencies


class IGlobal(IGlobalBase):
    """
    Global configuration for the Landing.ai Extract node.

    The node fetches its key when the pipeline starts.
    """

    def __init__(self):
        """Declare instance attributes; heavy initialization happens in beginGlobal."""
        super().__init__()
        self._extractor = None
        self._http_client = None

    def beginGlobal(self):
        """
        Fetch the node's Landing.ai connection, install the dependencies and build the shared extractor from its key.
        """
        # deferred: an engine-path import; a client one caller shares keeps no cookies
        from ai.common.utils import no_cookies
        from ai.common.utils.outbound import httpx_kwargs

        debug('Landing.ai Extract Global: starting global initialization')

        # Asked first, so a node with no connection is refused before anything is installed
        creds = self.server.credentials('landing_ai')
        base_url = api_base(creds.fields.get('region'))

        ensure_dependencies()

        from .extract import Extractor

        # One httpx client, shared by every extraction's ADE client
        self._http_client = httpx.Client(**httpx_kwargs(), cookies=no_cookies())

        self._extractor = Extractor(
            self.config.node.provider, self.config, creds.fields['apikey'], base_url, self._http_client
        )
        debug('Landing.ai Extract Global: extractor initialized')

    def extractor(self):
        """The shared client (an accessor: instances read IGlobal through methods)."""
        return self._extractor

    def endGlobal(self):
        """Release the extractor and close the httpx client its extractions sent through."""
        debug('Landing.ai Extract Global: cleanup')
        self._extractor = None
        http_client, self._http_client = self._http_client, None
        if http_client is not None:
            http_client.close()
