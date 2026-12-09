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

import os

import httpx
from rocketlib import IGlobalBase, debug


class IGlobal(IGlobalBase):
    """
    Global configuration for the Reducto node.

    The node fetches its key when the pipeline starts.
    """

    def __init__(self):
        """Declare instance attributes; heavy initialization happens in beginGlobal."""
        super().__init__()
        self.parser = None
        self._http_client = None

    def beginGlobal(self):
        """
        Install the dependencies, fetch the node's Reducto connection and create the parser from its key.

        The parser goes to the connection's custom endpoint when it names one, else to Reducto's public API. A
        custom endpoint's CA, when the connection names one, is trusted beside the usual roots.
        """
        # deferred: an engine-path import; a client one caller shares keeps no cookies
        from ai.common.utils import no_cookies, refuse_key_in_clear
        from ai.common.utils.outbound import connection_httpx_kwargs

        debug('Reducto Global: Starting global initialization')

        self.ensureDependencies()

        # Import what we need
        debug('Reducto Global: Importing parser module')
        from .parser import REDUCTO_API_BASE, Parser

        # Get our bag
        bag = self.IEndpoint.endpoint.bag
        debug('Reducto Global: Retrieved endpoint bag')

        creds = self.server.credentials('reducto')
        custom = str(creds.fields.get('customEndpoint') or '').strip().rstrip('/')
        base_url = custom or REDUCTO_API_BASE
        # A custom endpoint's own CA; Reducto's public API holds a public certificate, so with none it is not used
        ca = str(creds.fields.get('caCertificate') or '').strip() if custom else ''
        apikey = creds.fields['apikey']
        if apikey:
            # Every upload and parse carries the key: one crossing a network unencrypted is refused before the
            # client exists, a Reducto on this machine excepted
            refuse_key_in_clear(
                base_url, sender='This Reducto connection', secret='its API key', field='custom endpoint'
            )

        # One httpx client, shared by every parse's Reducto client: certifi's roots, which httpx verified with
        # before, with the server's outbound CA and the connection's own beside them
        self._http_client = httpx.Client(**connection_httpx_kwargs(ca, base='certifi'), cookies=no_cookies())

        # Initialize the parser on the connection
        debug('Reducto Global: Initializing parser')
        self.parser = Parser(self.config.node.provider, bag, apikey, base_url, self._http_client)

    def ensureDependencies(self):
        """Ensure the dependencies are installed."""
        from depends import depends

        requirements = os.path.dirname(os.path.realpath(__file__)) + '/requirements.txt'
        depends(requirements)

    def endGlobal(self):
        """Clean up resources when global configuration is being destroyed."""
        debug('Reducto Global: Starting global cleanup')
        # Release this control's parser and close the client its parses sent through
        self.parser = None
        http_client, self._http_client = self._http_client, None
        if http_client is not None:
            http_client.close()
        debug('Reducto Global: Cleanup completed')
