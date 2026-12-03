# =============================================================================
# MIT License
# Copyright (c) 2026 AltVision Team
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
from rocketlib import IGlobalBase


class IGlobal(IGlobalBase):
    """Global handler for the Accessibility Describe node.

    Manages the singleton lifecycle of the Gemini Vision chat instance
    used for accessibility-optimized scene descriptions. The node holds no
    key: its service declares a ``gemini`` credential, so the server
    resolves the connection its caller's levels chose, and the chat reaches
    Gemini through the egress proxy, which writes the connection's key into
    each request.
    """

    chat = None

    def beginGlobal(self):
        """Build the chat on the node's connection at the egress proxy.

        Raises:
            GatewayError: This engine has no egress proxy, or the node has no connection.
        """
        from depends import depends  # type: ignore

        requirements = os.path.dirname(os.path.realpath(__file__)) + '/requirements.txt'
        depends(requirements)
        from .accessibility_vision import Chat

        # Shared runtime state
        bag = self.IEndpoint.endpoint.bag

        # The connection's URL and label at the proxy; no key is in either
        credential = self.server.credential()

        # Create the chat interface on the resolved config (defaults applied, flat)
        self.chat = Chat(self.config.node.provider, self.config, bag, credential)

    def endGlobal(self):
        """Close the client the chat's SDK sends through and drop the chat."""
        chat, self.chat = self.chat, None
        if chat is not None:
            chat.close()
