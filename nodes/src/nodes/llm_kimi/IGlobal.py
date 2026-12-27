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
from rocketlib import IGlobalBase
from ai.common.chat import ChatBase


class IGlobal(IGlobalBase):
    """
    Global handler for the Kimi (Moonshot) LLM node.

    The node fetches its ``moonshot`` connection (the key and its region)
    when the pipeline starts and builds the chat from it.
    """

    chat: Optional[ChatBase] = None

    def beginGlobal(self):
        """Fetch the node's Moonshot AI connection and build the chat from its key and region."""
        from depends import depends  # type: ignore

        # Load the requirements
        requirements = os.path.dirname(os.path.realpath(__file__)) + '/requirements.txt'
        depends(requirements)

        from .kimi import Chat

        # Get our bag
        bag = self.IEndpoint.endpoint.bag

        # The node's Moonshot AI connection; one with no region (or a blank one) is International
        creds = self.server.credentials('moonshot')
        region = (creds.fields.get('region') or '').strip() or 'global'

        # Get this nodes config
        config = self.config

        # Get a chat to interface
        self._chat = Chat(self.config.node.provider, config, bag, creds.fields['apikey'], region)
        # Every call's model is checked against the models the connection allows
        self._chat.connection = creds

    def endGlobal(self):
        """Close the chat's clients and let it go."""
        chat, self._chat = getattr(self, '_chat', None), None
        if chat is not None:
            chat.close()
