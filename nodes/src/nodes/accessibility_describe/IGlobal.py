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
    used for accessibility-optimized scene descriptions, built from the
    Gemini API key of the node's ``google`` connection (API key mode).
    """

    chat = None

    def beginGlobal(self):
        """Fetch the node's Google connection (API key mode) and build the chat from its key."""
        from depends import depends  # type: ignore

        requirements = os.path.dirname(os.path.realpath(__file__)) + '/requirements.txt'
        depends(requirements)
        from .accessibility_vision import Chat

        # Shared runtime state
        bag = self.IEndpoint.endpoint.bag

        # The node's Google connection, in API key mode (the server refuses
        # another mode): the Gemini API key comes from its fields
        creds = self.server.credentials('google')

        # Create the chat interface on the resolved config (defaults applied, flat)
        self.chat = Chat(self.config.node.provider, self.config, bag, creds.fields['apikey'])
        # Every call's model is checked against the models the connection allows
        self.chat.connection = creds

    def endGlobal(self):
        """Close the chat's client and drop the chat."""
        chat, self.chat = self.chat, None
        if chat is not None:
            chat.close()
