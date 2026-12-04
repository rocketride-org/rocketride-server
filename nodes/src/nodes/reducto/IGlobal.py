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

from rocketlib import IGlobalBase, debug

from ai.egress.sdk import sdk_http_client

#: The variable that once chose this node's Reducto endpoint (the EU or AU platform, or your own Reducto).
BASE_URL_ENV = 'REDUCTO_BASE_URL'

#: Why the node will not start while that variable is set, and how the endpoint it chose is kept: fixed, it names no value.
BASE_URL_ENV_REFUSED = (
    "REDUCTO_BASE_URL is set in the engine's environment: it chose this node's Reducto endpoint (the EU or "
    "AU platform, or your own Reducto), which is now the Custom endpoint of the node's Reducto connection "
    '(Settings > Agent Connections). Set that address there, then unset REDUCTO_BASE_URL; with it unset '
    'and no Custom endpoint, the node uses https://platform.reducto.ai.'
)


class IGlobal(IGlobalBase):
    """
    Global configuration for the Reducto node.

    The node holds no key: its service declares a ``reducto`` credential, so
    the server resolves the connection the caller's levels chose, and the
    parser's Reducto clients reach Reducto through the egress proxy, which
    writes the connection's key into each request.
    """

    def __init__(self):
        """Declare instance attributes; heavy initialization happens in beginGlobal."""
        super().__init__()
        self.parser = None
        self._http_client = None

    def beginGlobal(self):
        """
        Install the dependencies and create the parser on the node's connection at the egress proxy.

        Raises:
            GatewayError: This engine has no egress proxy, or the node has no connection.
            RuntimeError: REDUCTO_BASE_URL is set (R344: a pipe that reached the EU
                or AU platform, or its own Reducto, is never moved to another one silently).
        """
        debug('Reducto Global: Starting global initialization')

        # The variable once chose the endpoint; now the connection's Custom endpoint
        # does. The node cannot see which endpoint its connection names, so while the
        # variable is set it refuses rather than risk sending documents to another
        # platform; the message says where the address goes (R344 L7)
        if os.getenv(BASE_URL_ENV):
            raise RuntimeError(BASE_URL_ENV_REFUSED)

        self.ensureDependencies()

        # Import what we need
        debug('Reducto Global: Importing parser module')
        from .parser import Parser

        # Get our bag
        bag = self.IEndpoint.endpoint.bag
        debug('Reducto Global: Retrieved endpoint bag')

        # The connection's URL and label at the proxy; no key is in either
        credential = self.server.credential()

        # One httpx client carrying the proxy's hooks, shared by every parse's Reducto client
        self._http_client = sdk_http_client(credential)

        # Initialize the parser on the connection
        debug('Reducto Global: Initializing parser')
        self.parser = Parser(self.config.node.provider, bag, credential, self._http_client)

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
