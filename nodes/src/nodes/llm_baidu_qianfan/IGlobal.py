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
from typing import Optional

from ai.common.chat import ChatBase
from rocketlib import IGlobalBase


class IGlobal(IGlobalBase):
    """
    The control's Baidu Qianfan chat.

    The node holds no key: its service declares a ``qianfan`` credential, so
    the server resolves the connection its caller's levels chose (which names
    the region: China's API or the international one), and the chat reaches
    Qianfan through the egress proxy, which writes the connection's key into
    each request.
    """

    chat: Optional[ChatBase] = None

    def beginGlobal(self):
        """
        Build the control's chat on the node's connection at the egress proxy.

        Raises:
            GatewayError: This engine has no egress proxy, or the node has no connection.
        """
        from depends import depends  # type: ignore

        requirements = os.path.dirname(os.path.realpath(__file__)) + '/requirements.txt'
        depends(requirements)

        from .qianfan_client import Chat

        bag = self.IEndpoint.endpoint.bag

        # The connection's URL and label at the proxy; no key is in either
        credential = self.server.credential()

        config = self.config
        self._chat = Chat(self.config.node.provider, config, bag, credential)

    def endGlobal(self):
        """Close the chat's clients and let it go."""
        chat, self._chat = getattr(self, '_chat', None), None
        if chat is not None:
            chat.close()
