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
from rocketlib import IGlobalBase
from ai.common.chat import ChatBase


class IGlobal(IGlobalBase):
    """
    The control's Mistral Vision chat.

    The node holds no key: its service declares a ``mistral`` credential, so
    the server resolves the connection its caller's levels chose, and the chat
    reaches Mistral AI through the egress proxy, which writes the connection's
    key into each request.
    """

    chat: ChatBase | None = None

    def beginGlobal(self):
        """
        Build the control's chat on the node's connection at the egress proxy.

        Raises:
            GatewayError: This engine has no egress proxy, or the node has no connection.
        """
        from depends import depends  # type: ignore

        requirements = os.path.dirname(os.path.realpath(__file__)) + '/requirements.txt'
        depends(requirements)
        from .mistral_vision import Chat

        # Shared runtime state
        bag = self.IEndpoint.endpoint.bag
        # The connection's URL and label at the proxy; no key is in either
        credential = self.server.credential()
        # Get this node's config
        config = self.config
        # Get a chat to interface
        self._chat = Chat(self.config.node.provider, config, bag, credential)

    def endGlobal(self):
        """Close the chat's clients and clear the chat."""
        chat, self._chat = getattr(self, '_chat', None), None
        if chat is not None:
            chat.close()
