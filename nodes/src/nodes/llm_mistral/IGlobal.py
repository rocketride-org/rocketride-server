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
from typing import Optional


class IGlobal(IGlobalBase):
    """The Mistral AI chat of one caller, built from the key of the node's ``mistral`` connection."""

    chat: Optional[ChatBase] = None

    def beginGlobal(self):
        """Fetch the node's Mistral connection and build the chat from its key."""
        from depends import depends  # type: ignore

        requirements = os.path.dirname(os.path.realpath(__file__)) + '/requirements.txt'
        depends(requirements)

        # Import the Mistral chat implementation
        from .mistral import Chat

        # Get our bag for sharing data across pipeline components
        bag = self.IEndpoint.endpoint.bag

        # The node's connection: the key comes from its fields
        creds = self.server.credentials('mistral')

        # Get this node's configuration from the service definition
        config = self.config

        # Initialize the Mistral chat interface with configuration
        self._chat = Chat(self.config.node.provider, config, bag, creds.fields['apikey'])
        # Every call's model is checked against the models the connection allows
        self._chat.connection = creds

    def endGlobal(self):
        """Close the chat's client and clear it."""
        chat, self._chat = getattr(self, '_chat', None), None
        if chat is not None:
            chat.close()
