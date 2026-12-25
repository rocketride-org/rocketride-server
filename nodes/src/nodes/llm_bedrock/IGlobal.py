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
    """The Bedrock chat of one caller, built from the access key and the Region of the node's ``aws`` connection."""

    chat: ChatBase | None = None

    def beginGlobal(self):
        """Fetch the node's AWS connection and build the chat from its access key and its Region."""
        from depends import depends  # type: ignore

        # Load the requirements
        requirements = os.path.dirname(os.path.realpath(__file__)) + '/requirements.txt'
        depends(requirements)

        from .bedrock import Chat

        # Get our bag
        bag = self.IEndpoint.endpoint.bag

        # The node's connection: the access key, a session token for temporary credentials, and the Region the
        # requests go to, come from its fields
        creds = self.server.credentials('aws')

        # Get a chat to interface
        self._chat = Chat(
            self.config.node.provider,
            self.config,
            bag,
            creds.fields.get('accessKeyId'),
            creds.fields.get('secretAccessKey'),
            creds.fields.get('sessionToken'),
            region=creds.fields.get('region'),
        )
        # Every call's model is checked against the models the connection allows
        self._chat.connection = creds

    def endGlobal(self):
        """Close the chat's clients and let it go.

        Called when the filter is being destroyed or reset.
        """
        chat, self._chat = getattr(self, '_chat', None), None
        if chat is not None:
            chat.close()
